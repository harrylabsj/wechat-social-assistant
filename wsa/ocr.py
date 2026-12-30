from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import tempfile
import time
import zlib

from .observations import OCRObservation, observation_from_mapping
from .settings import ensure_output_directory, secure_directory, secure_file


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = Path(__file__).resolve().parent
SOURCE_ROOT = PROJECT_ROOT / "tools"
PACKAGED_SOURCE_ROOT = PACKAGE_ROOT / "native"
OCR_SOURCE = PACKAGED_SOURCE_ROOT / "macos_ocr.swift"
FRONTMOST_SOURCE = (
    SOURCE_ROOT / "macos_frontmost_app.swift"
    if (SOURCE_ROOT / "macos_frontmost_app.swift").exists()
    else PACKAGED_SOURCE_ROOT / "macos_frontmost_app.swift"
)
FRONTMOST_WINDOW_SOURCE = (
    SOURCE_ROOT / "macos_frontmost_window.swift"
    if (SOURCE_ROOT / "macos_frontmost_window.swift").exists()
    else PACKAGED_SOURCE_ROOT / "macos_frontmost_window.swift"
)
PROJECT_BINARY_ROOT = PROJECT_ROOT / "bin"
# A source checkout may keep compiled helpers beside ``tools``.  Installed
# wheels must never try to write into site-packages, so they use a per-user
# cache instead.
if (SOURCE_ROOT / "macos_ocr.swift").exists() and os.access(PROJECT_ROOT, os.W_OK):
    BINARY_ROOT = PROJECT_BINARY_ROOT
else:
    BINARY_ROOT = Path.home() / "Library" / "Caches" / "wechat-social-assistant" / "bin"
OCR_BINARY = BINARY_ROOT / "macos_ocr_direct_v344"
FRONTMOST_BINARY = BINARY_ROOT / "macos_frontmost_app"
FRONTMOST_WINDOW_BINARY = BINARY_ROOT / "macos_frontmost_window"

# The watch loop calls these helpers unattended, so every external process is
# bounded: a hung ``screencapture`` or OCR run must fail the cycle, not stall
# capture forever.
SCREENSHOT_TIMEOUT_SECONDS = 30
OCR_TIMEOUT_SECONDS = 60
HELPER_TIMEOUT_SECONDS = 10
SIPS_TIMEOUT_SECONDS = 30
SWIFT_COMPILE_TIMEOUT_SECONDS = 120


class CaptureError(RuntimeError):
    def __init__(self, message: str, *, stage: str | None = None, code: str | None = None):
        super().__init__(message)
        self.stage = stage
        self.code = code


class NoVisibleWindowError(CaptureError):
    def __init__(self, message: str = "frontmost application has no visible window", *, stage: str = "window_lookup"):
        super().__init__(message, stage=stage, code="no_visible_window")


class WindowSwitchedError(CaptureError):
    def __init__(self, message: str = "目标窗口已切换，已停止采集。", *, stage: str = "capture"):
        super().__init__(message, stage=stage, code="window_switched")


class ScreenPermissionError(CaptureError):
    def __init__(self, message: str = "Screen Recording permission not granted", *, stage: str = "permission"):
        super().__init__(message, stage=stage, code="screen_permission_denied")


def _run(args: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    """Run a helper process with a hard timeout.

    A helper that hangs must end this capture cycle with an error, not block
    the watch loop forever -- the watcher logs the failure and keeps going.
    """

    try:
        return subprocess.run(args, text=True, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise CaptureError(f"{' '.join(args[:2])} timed out after {timeout}s", stage="helper", code="timeout") from exc


class OCRText(str):
    """String-compatible OCR result carrying structured observations."""

    def __new__(cls, text: str, observations: tuple[OCRObservation, ...] = ()):
        instance = super().__new__(cls, text)
        instance.observations = observations
        return instance


@dataclass(frozen=True)
class FrontmostAppStatus:
    name: str | None
    method: str
    detail: str


@dataclass(frozen=True)
class CropRegion:
    x: int
    y: int
    width: int
    height: int


def capture_screenshot(
    output_path: Path | str,
    *,
    mode: str = "screen",
    crop: str | None = None,
    crop_preset: str = "none",
    backend: str = "legacy",
    allowed_apps: tuple[str, ...] = (),
    window_id: int | None = None,
) -> Path:
    """Capture through the selected perception connector."""

    from .connectors import CaptureRequest, capture_connector

    if mode == "window":
        current = frontmost_window_id(allowed_apps)
        if window_id is not None and current != window_id:
            raise WindowSwitchedError("目标窗口已切换，已停止采集。", stage="capture")
        window_id = current
    try:
        captured = capture_connector(mode).capture(
            CaptureRequest(
                output_path=Path(output_path),
                mode=mode,
                crop=crop,
                crop_preset=crop_preset,
                backend=backend,
                window_id=window_id,
            )
        )
    except (NoVisibleWindowError, WindowSwitchedError, ScreenPermissionError):
        raise
    except RuntimeError as exc:
        if mode == "window":
            try:
                after = frontmost_window_id(allowed_apps)
            except (NoVisibleWindowError, WindowSwitchedError):
                raise
            except CaptureError:
                pass
            else:
                if window_id is not None and after != window_id:
                    raise WindowSwitchedError("窗口已切换，已停止采集。", stage="capture") from exc
        if isinstance(exc, CaptureError):
            if exc.stage is None:
                exc.stage = "capture"
            raise
        raise CaptureError(str(exc), stage="capture", code="capture_failed") from exc
    if mode == "window":
        try:
            if frontmost_window_id(allowed_apps) != window_id:
                raise WindowSwitchedError("窗口已切换，已丢弃此次采集。", stage="capture")
        except CaptureError:
            captured.unlink(missing_ok=True)
            raise
    return captured


def accessibility_text_capture(*, stable_frames: int = 1, stable_interval: float = 0.12):
    """Read the frontmost app's Accessibility text tree.

    The return value is a ``TextCapture`` carrying a string-compatible text
    payload and structured observations.  It is kept next to the OCR helpers
    so CLI callers can use the same ingest path and transparently fall back to
    screenshot OCR when AX is unavailable.
    """

    from .connectors import merge_text_captures, text_connector

    try:
        frame_count = int(stable_frames)
    except (TypeError, ValueError) as exc:
        raise CaptureError("stable_frames must be an integer >= 1") from exc
    if frame_count < 1:
        raise CaptureError("stable_frames must be >= 1")
    try:
        interval = max(0.0, min(float(stable_interval), 2.0))
    except (TypeError, ValueError) as exc:
        raise CaptureError("stable_interval must be a number") from exc

    try:
        connector = text_connector("accessibility")
        captures = []
        for index in range(frame_count):
            captures.append(connector.read_text())
            if index + 1 < frame_count and interval:
                time.sleep(interval)
        return merge_text_captures(captures, min_stable_frames=frame_count)
    except RuntimeError as exc:
        raise CaptureError(str(exc)) from exc


def _capture_chat_only(output_path, capture):
    """Publish only a validated crop. Discard the private raw frame on any error."""
    target = Path(output_path)
    ensure_output_directory(target.parent)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        frame = Path(tmp) / "frame.png"
        capture(frame)
        region = resolve_crop_region(frame, crop_preset="wechat-chat")
        if region is None:
            raise CaptureError("无法确认聊天区域", stage="capture", code="missing_divider")
        crop_image(frame, region)
        if image_size(frame) != (region.width, region.height):
            raise CaptureError("裁剪尺寸异常", stage="capture", code="crop_mismatch")
        secure_file(frame).replace(target)
    return target


def _capture_screenshot_legacy(
    output_path: Path | str,
    *,
    mode: str = "screen",
    crop: str | None = None,
    crop_preset: str = "none",
    window_id: int | None = None,
) -> Path:
    if crop_preset == "wechat-chat" and not crop:
        return _capture_chat_only(output_path, lambda frame: _capture_screenshot_legacy(
            frame, mode=mode, window_id=window_id))
    path = Path(output_path)
    secure_directory(path.parent)
    args = ["screencapture", "-x", "-o"]
    if mode == "window":
        # ``-W`` opens an interactive picker and cannot be used safely by a
        # background watcher. Resolve the already-frontmost WeChat window to
        # an ID and capture only that window.
        args.extend(["-l", str(window_id or frontmost_window_id())])
    elif mode != "screen":
        raise ValueError("mode must be 'screen' or 'window'")
    args.append(str(path))
    result = _run(args, timeout=SCREENSHOT_TIMEOUT_SECONDS)
    if result.returncode != 0:
        detail = result.stderr.strip() or "screencapture failed"
        lowered = detail.lower()
        if "permission" in lowered or "not authorized" in lowered or "denied" in lowered:
            raise ScreenPermissionError(detail, stage="permission")
        raise CaptureError(detail, stage="capture", code="screencapture_failed")
    region = resolve_crop_region(path, crop=crop, crop_preset=crop_preset)
    if region:
        crop_image(path, region)
    # screencapture (and the sips crop above) write under the process umask;
    # a chat screenshot must end up owner-only like the rest of the data.
    return secure_file(path)


def ocr_image(image_path: Path | str, *, build: bool = True) -> str:
    observations = ocr_image_observations(image_path, build=build)
    return OCRText("\n".join(observation.text for observation in observations), observations)


def ocr_image_observations(image_path: Path | str, *, build: bool = True, body_crop: bool = False) -> tuple[OCRObservation, ...]:
    system = platform.system()
    if system == "Windows":
        from . import windows_ocr
        return windows_ocr.ocr_image_observations(image_path)
    if system != "Darwin":
        raise CaptureError("OCR helper supports macOS (Vision) and Windows (Windows.Media.Ocr offline OCR) only.")
    binary = ensure_ocr_helper() if build else OCR_BINARY
    if not binary.exists():
        raise CaptureError(f"OCR helper is not built. Run: swiftc {OCR_SOURCE} -o {OCR_BINARY}")
    result = _run([str(binary), str(image_path)] + (["body-crop"] if body_crop else []), timeout=OCR_TIMEOUT_SECONDS)
    if result.returncode != 0:
        raise CaptureError(result.stderr.strip() or "OCR failed")
    return _parse_ocr_output(result.stdout)


def _parse_ocr_output(output: str) -> tuple[OCRObservation, ...]:
    observations: list[OCRObservation] = []
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    for index, line in enumerate(lines):
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            # Keep compatibility with an older helper binary that printed
            # plain text lines while the source is being upgraded.
            observations.append(OCRObservation(text=line, source="vision-legacy", sequence=index))
            continue
        if isinstance(payload, dict):
            observation = observation_from_mapping(payload, source="vision")
            observations.append(OCRObservation(**{**observation.__dict__, "sequence": index}))
            continue
        if isinstance(payload, list):
            for item in payload:
                if isinstance(item, dict):
                    observations.append(observation_from_mapping(item, source="vision"))
    return tuple(
        OCRObservation(**{**observation.__dict__, "sequence": index})
        for index, observation in enumerate(observations)
        if observation.text.strip()
    )


def _require_swiftc() -> str:
    """Fail with an actionable message instead of a bare FileNotFoundError.

    A PyPI install needs no source checkout, so the Swift helpers are compiled
    on first use.  Machines without the Xcode Command Line Tools have no
    ``swiftc`` at all, and that is the most common first-run failure.
    """

    swiftc = shutil.which("swiftc")
    if not swiftc:
        raise CaptureError(
            "需要 Xcode Command Line Tools 才能编译 macOS 采集/OCR 组件："
            "请运行 xcode-select --install 后重试。"
        )
    return swiftc


def ensure_ocr_helper() -> Path:
    if _needs_build(OCR_SOURCE, OCR_BINARY):
        _compile_swift(OCR_SOURCE, OCR_BINARY)
    return OCR_BINARY


def ensure_frontmost_helper() -> Path:
    if _needs_build(FRONTMOST_SOURCE, FRONTMOST_BINARY):
        _compile_swift(FRONTMOST_SOURCE, FRONTMOST_BINARY)
    return FRONTMOST_BINARY


def ensure_frontmost_window_helper() -> Path:
    if _needs_build(FRONTMOST_WINDOW_SOURCE, FRONTMOST_WINDOW_BINARY):
        _compile_swift(FRONTMOST_WINDOW_SOURCE, FRONTMOST_WINDOW_BINARY)
    return FRONTMOST_WINDOW_BINARY


def _compile_swift(source: Path, binary: Path) -> Path:
    """Compile a Swift helper into place atomically.

    swiftc writes the binary in one shot, so a concurrent build or a compile
    killed mid-run must never leave a half-written helper at the real path --
    ``_needs_build`` trusts mtimes and would keep shipping the broken binary.
    Compile to a temp name beside the target and rename instead; two racing
    builds each produce a complete binary and the last rename wins.
    """

    _require_swiftc()
    binary.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{binary.name}.", suffix=".tmp", dir=binary.parent)
    os.close(fd)
    temp_binary = Path(temp_name)
    try:
        result = _run(["swiftc", str(source), "-o", str(temp_binary)], timeout=SWIFT_COMPILE_TIMEOUT_SECONDS)
        if result.returncode != 0:
            raise CaptureError(result.stderr.strip() or "swiftc failed")
        os.replace(temp_binary, binary)
    except BaseException:
        temp_binary.unlink(missing_ok=True)
        raise
    return binary


def frontmost_window_id(allowed_apps: tuple[str, ...] = ()) -> int:
    system = platform.system()
    if system == "Windows":
        from . import windows_capture
        return windows_capture.frontmost_window_id(allowed_apps)
    if system != "Darwin":
        raise CaptureError("window capture supports macOS and Windows only.", stage="window_lookup", code="unsupported_platform")
    try:
        binary = ensure_frontmost_window_helper()
    except Exception as exc:
        raise CaptureError(f"frontmost window helper unavailable: {exc}", stage="window_lookup", code="helper_unavailable") from exc
    result = _run([str(binary), *allowed_apps], timeout=HELPER_TIMEOUT_SECONDS)
    if result.returncode != 0:
        detail = result.stderr.strip() or "frontmost window lookup failed"
        lowered = detail.lower()
        if result.returncode == 2 or "no visible window" in lowered:
            raise NoVisibleWindowError(detail, stage="window_lookup")
        if result.returncode == 3 or "请切换到微信" in detail:
            raise WindowSwitchedError(detail, stage="window_lookup")
        raise CaptureError(detail, stage="window_lookup", code="window_lookup_failed")
    try:
        window_id = int(result.stdout.strip())
    except ValueError as exc:
        raise CaptureError("frontmost window helper returned an invalid window id", stage="window_lookup", code="invalid_window_id") from exc
    if window_id <= 0:
        raise CaptureError("frontmost window helper returned an invalid window id", stage="window_lookup", code="invalid_window_id")
    return window_id


def next_capture_path(root: Path | str, *, captures_dir: Path | str | None = None) -> Path:
    timestamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
    directory = Path(captures_dir) if captures_dir is not None else Path(root) / "captures"
    return directory / f"wechat-{timestamp}.png"


def parse_crop_spec(spec: str) -> CropRegion:
    parts = [part.strip() for part in spec.split(",")]
    if len(parts) != 4:
        raise ValueError("crop must be x,y,width,height")
    try:
        x, y, width, height = (int(part) for part in parts)
    except ValueError as exc:
        raise ValueError("crop values must be integers") from exc
    region = CropRegion(x=x, y=y, width=width, height=height)
    _validate_positive_region(region)
    return region


def image_size(image_path: Path | str) -> tuple[int, int]:
    if platform.system() == "Windows":
        from . import windows_capture
        try:
            return windows_capture.png_image_size(image_path)
        except (OSError, ValueError) as exc:
            raise CaptureError(str(exc), stage="capture", code="image_size_failed") from exc
    result = _run(
        ["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(image_path)],
        timeout=SIPS_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise CaptureError(result.stderr.strip() or "failed to inspect image size")
    width = height = None
    for line in result.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("pixelWidth:"):
            width = int(stripped.split(":", 1)[1].strip())
        elif stripped.startswith("pixelHeight:"):
            height = int(stripped.split(":", 1)[1].strip())
    if width is None or height is None:
        raise CaptureError("failed to parse image size")
    return width, height


def resolve_crop_region(
    image_path: Path | str,
    *,
    crop: str | None = None,
    crop_preset: str = "none",
) -> CropRegion | None:
    if crop:
        region = parse_crop_spec(crop)
    elif crop_preset == "none":
        return None
    elif crop_preset == "wechat-chat":
        # Dynamically detect the chat pane divider and input-box divider instead of
        # hardcoding a fixed window split ratio.
        path = Path(image_path)
        try:
            from . import windows_capture
            width, height, rgba = windows_capture.decode_png_rgba(path.read_bytes())
        except (OSError, ValueError, struct.error, zlib.error) as exc:
            raise CaptureError("无法读取窗口截图", stage="capture", code="invalid_image") from exc
        pane = windows_capture.detect_chat_pane(width, height, rgba)
        if not pane:
            raise CaptureError("无法确认聊天分栏", stage="capture", code="missing_divider")
        pane_x, _, pane_w, header_h = pane
        input_top = windows_capture.detect_input_top(width, height, rgba, pane_x, header_h)
        if input_top is None:
            raise CaptureError("无法确认输入框边界", stage="capture", code="missing_divider")
        region = CropRegion(
            x=pane_x,
            y=0,
            width=pane_w,
            height=max(header_h + 1, min(height, input_top)),
        )
        _validate_region_inside_image(region, (width, height))
        return region
    else:
        raise ValueError(f"unknown crop preset: {crop_preset}")
    _validate_region_inside_image(region, image_size(image_path))
    return region


def crop_image(image_path: Path | str, region: CropRegion) -> None:
    path = Path(image_path)
    if platform.system() == "Windows":
        from . import windows_capture
        try:
            windows_capture.crop_png_file(path, region.x, region.y, region.width, region.height)
            return
        except (OSError, ValueError) as exc:
            raise CaptureError(str(exc), stage="capture", code="crop_failed") from exc
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        temp_path = Path(tmp) / path.name
        result = _run(
            [
                "sips",
                "-c",
                str(region.height),
                str(region.width),
                "--cropOffset",
                str(region.y),
                str(region.x),
                str(path),
                "--out",
                str(temp_path),
            ],
            timeout=SIPS_TIMEOUT_SECONDS,
        )
        if result.returncode != 0:
            raise CaptureError(result.stderr.strip() or "failed to crop image")
        secure_file(temp_path).replace(path)



def frontmost_app_name() -> str | None:
    return frontmost_app_status().name


def frontmost_app_status() -> FrontmostAppStatus:
    if platform.system() == "Windows":
        from . import windows_capture
        return windows_capture.frontmost_app_status()
    swift_status = _frontmost_app_from_swift()
    if swift_status.name:
        return swift_status
    fallback_status = _frontmost_app_from_osascript()
    if fallback_status.name:
        return fallback_status
    return FrontmostAppStatus(
        name=None,
        method=f"{swift_status.method}+{fallback_status.method}",
        detail=f"{swift_status.detail}; {fallback_status.detail}",
    )


def _frontmost_app_from_swift() -> FrontmostAppStatus:
    if platform.system() != "Darwin":
        return FrontmostAppStatus(name=None, method="swift", detail="not macOS")
    try:
        binary = ensure_frontmost_helper()
    except Exception as exc:
        return FrontmostAppStatus(name=None, method="swift", detail=str(exc))
    try:
        result = _run([str(binary)], timeout=HELPER_TIMEOUT_SECONDS)
    except CaptureError as exc:
        return FrontmostAppStatus(name=None, method="swift", detail=str(exc))
    if result.returncode == 0:
        name = result.stdout.strip()
        if name:
            return FrontmostAppStatus(name=name, method="swift", detail="ok")
    detail = result.stderr.strip() or result.stdout.strip() or "frontmost helper failed"
    return FrontmostAppStatus(name=None, method="swift", detail=detail)


def _frontmost_app_from_osascript() -> FrontmostAppStatus:
    script = 'tell application "System Events" to get name of first application process whose frontmost is true'
    try:
        result = _run(["osascript", "-e", script], timeout=HELPER_TIMEOUT_SECONDS)
    except (OSError, CaptureError) as exc:
        return FrontmostAppStatus(name=None, method="osascript", detail=f"osascript unavailable: {exc}")
    if result.returncode == 0:
        name = result.stdout.strip()
        if name:
            return FrontmostAppStatus(name=name, method="osascript", detail="ok")
    detail = result.stderr.strip() or result.stdout.strip() or "osascript failed"
    return FrontmostAppStatus(name=None, method="osascript", detail=detail)


def _validate_positive_region(region: CropRegion) -> None:
    if region.x < 0 or region.y < 0 or region.width <= 0 or region.height <= 0:
        raise ValueError("crop values must describe a positive region")


def _validate_region_inside_image(region: CropRegion, size: tuple[int, int]) -> None:
    _validate_positive_region(region)
    image_width, image_height = size
    if region.x + region.width > image_width or region.y + region.height > image_height:
        raise ValueError("crop region is outside the image bounds")


def _needs_build(source: Path, binary: Path) -> bool:
    try:
        source_mtime = source.stat().st_mtime
    except OSError as exc:
        # A missing helper source means a broken installation; say so instead
        # of letting the stat failure surface as a bare FileNotFoundError.
        raise CaptureError(f"Swift 助手源码缺失（安装可能不完整）：{source}") from exc
    try:
        binary_mtime = binary.stat().st_mtime
    except FileNotFoundError:
        return True
    return source_mtime > binary_mtime


def _changed_tail(state, key, pixels, width, height, left, scan):
    """Reuse a stationary prefix only with a matching OCR overlap and an unchanged header."""
    import hashlib
    stride = width*4
    buf = memoryview(pixels)
    bands = []
    for y in range(0,height,32):
        digest = hashlib.sha256()
        for j in range(y,min(height,y+32)):
            digest.update(buf[j*stride+left*4:(j+1)*stride])
        bands.append(digest.digest())
    now = time.monotonic()
    previous = state.pop("pane",None)
    if previous and previous[0]==key and now-previous[3]<60:
        _, prior, rows, checked = previous
        change = next((i*32 for i,(a,b) in enumerate(zip(prior,bands)) if a!=b),None)
        if change is None:
            state["pane"]=previous
            return rows
        # Leave an unchanged line inside the new pass. A scroll, a tall bubble
        # across the cut or uncertain OCR falls back to a full reading.
        boxes = [(round(height*(1-r.bbox_y-r.bbox_height)),round(height*(1-r.bbox_y)),r)
                 for r in rows if r.bbox]
        stable = [(a,b,r) for a,b,r in boxes if b < change-12]
        if len(stable)>=2:
            top = stable[-1][0]-20
            if top>height*.28 and top<height*.78 and not any(a-6<=top<=b+6 for a,b,_ in boxes):
                try:
                    tail = scan("tail:"+str(top))
                except CaptureError:
                    tail = ()
                if tail and tail[0].bbox and tail[0].text==stable[-1][2].text and abs(
                        tail[0].bbox_y-stable[-1][2].bbox_y)<.005 and any(
                        r.bbox and height*(1-r.bbox_y)>=change for r in tail):
                    merged = tuple(r for a,b,r in boxes if b<top)+tuple(tail)
                    state["pane"]=(key,bands,merged,checked)
                    return merged
    body = scan("discard")
    if body:
        state["pane"]=(key,bands,body,now)
    return body


def _chat_text_rows(rows, left, width, height, header_height, *, rgba=None):
    """Exclude dense thumbnail text and embedded app cards before indexing."""
    if not width or not height or not header_height:
        return tuple(rows)
    rows = tuple(rows)
    pane = width * (1 - left)
    # Use the title bar as a font-size reference; group pins add a second line.
    unit = min(header_height, width / 12) / 3
    if unit <= 0:
        return rows
    blocked = set()
    runs = []
    for i, row in enumerate(rows):
        if not row.bbox:
            continue
        x = (row.bbox_x - left) * width
        y = (1 - row.bbox_y - row.bbox_height/2) * height
        h = row.bbox_height * height
        if row.text.strip() in ("小程序", "微信小程序") and i >= 3:
            # Require a compact, same-side card above its footer. Stop at
            # a clock, the other speaker, or a gap between separate bubbles.
            block = [i]
            last = y
            for j in range(i-1, max(-1, i-14), -1):
                prev = rows[j]
                if not prev.bbox:
                    break
                py = (1 - prev.bbox_y - prev.bbox_height/2) * height
                px = (prev.bbox_x - left) * width
                if (last - py > unit*2.8 or y - py > unit*12 or abs(px-x) > unit*10
                        or (x < pane/2) != (px < pane/2)
                        or re.fullmatch(r"\d{1,2}[:：]\d{2}", prev.text)):
                    break
                block.append(j)
                last = py
            if len(block) >= 4 and any(rows[j].bbox_height*height < unit*.85 for j in block[1:]):
                blocked.update(block)
        # Small logos on white document thumbnails can be the only text
        # recognized. Check nearby paper pixels, not the words in the logo.
        if (rgba is not None and h <= unit * .72 and abs(x - pane/2) > .12 * pane
                and row.text.strip().upper() not in {"PDF", "DOC", "DOCX", "XLS", "XLSX"}):
            cx = int((row.bbox_x + row.bbox_width/2) * width)
            cy = int(y)
            paper = 0
            for dy in range(-20, 21, 4):
                for dx in range(-40, 41, 4):
                    if not (width*left <= cx+dx < width and 0 <= cy+dy < height):
                        continue
                    pos = ((cy+dy)*width + cx+dx)*4
                    paper += min(rgba[pos:pos+3]) >= 253
            if paper >= 52:
                blocked.add(i)
        if h > unit * .55 or not row.text.strip():
            continue
        if not runs or y - runs[-1][-1][1] > unit*3 or abs(x-runs[-1][-1][2]) > unit*13:
            runs.append([])
        runs[-1].append((i, y, x))
    for run in runs:
        if len(run) >= 4 and sum(len(rows[i].text) for i, _, _ in run) >= 25:
            blocked.update(i for i, _, _ in run)
    return tuple(r for i, r in enumerate(rows) if i not in blocked)


def direct_ocr(image_path, *, retain=False, on_skip=None, crop_only=False, incremental=None):
    """Inspect the same immutable snapshot twice. Only OCR the chat if the header passes."""
    if platform.system() == "Windows":
        from . import windows_capture
        return windows_capture.direct_ocr_windows(image_path, retain=retain, on_skip=on_skip, crop_only=crop_only)
    from .direct import body_looks_like_group, resolve_header, search_anchor
    binary = ensure_ocr_helper()

    def scan(*args):
        result = _run([str(binary), str(image_path), *args], timeout=OCR_TIMEOUT_SECONDS)
        if result.returncode:
            raise CaptureError("私聊区域识别失败", stage="ocr", code="ocr_failed")
        return _parse_ocr_output(result.stdout)

    from dataclasses import replace
    top = scan("header")
    title, reason = resolve_header(top)
    if not title:
        if on_skip:
            on_skip(reason)
        return None
    panel = title.source == "vision-right-validated"
    x = float(top[0].source.split("@")[1]) if panel else max(0.0, title.bbox_x - .004)
    search = next((r for r in top if search_anchor(r)), None)
    if crop_only:
        # Fail closed if an older helper ignores the crop-only argument.
        with Path(image_path).open("rb") as handle:
            old_width, old_height = struct.unpack(">II", handle.read(24)[16:])
        scan("body", str(x), "crop")
        with Path(image_path).open("rb") as handle:
            width, height = struct.unpack(">II", handle.read(24)[16:])
        if abs(width-old_width*(1-x))>2 or not .35 <= height/old_height <= .87:
            raise CaptureError("私聊截图裁剪尺寸异常", stage="ocr", code="crop_mismatch")
        return title, search, x, height/old_height
    pane = None
    body_path = Path(image_path)
    detected_emojis = []
    masked_tmp = None
    try:
        from . import emoji_vision, windows_capture
        img_w, img_h, img_rgba = windows_capture.decode_png_rgba(body_path.read_bytes())
        pane = windows_capture.detect_chat_pane(img_w, img_h, img_rgba)
        if pane:
            px, _, pw, ph = pane
            b_left = max(px, int(img_w * x))
            b_bottom = windows_capture.detect_input_top(img_w, img_h, img_rgba, px, ph)
            if b_bottom is None:
                return None
            if img_w - b_left > 200 and b_bottom - ph > 120:
                cw, ch, crop_buf = windows_capture.crop_rgba(img_w, img_h, img_rgba, b_left, ph, img_w - b_left, b_bottom - ph)
                detected_emojis, masked_crop = emoji_vision.detect_and_mask_emojis(
                    cw, ch, crop_buf, crop_x=b_left, crop_y=ph, full_width=img_w, full_height=img_h
                )
                if detected_emojis:
                    # Splice masked body region back into a temp copy of the full frame for macos_ocr body pass.
                    full_masked = bytearray(img_rgba)
                    for row_idx in range(ch):
                        dst_off = ((ph + row_idx) * img_w + b_left) * 4
                        src_off = row_idx * cw * 4
                        full_masked[dst_off : dst_off + cw * 4] = masked_crop[src_off : src_off + cw * 4]
                    fd, tmp_name = tempfile.mkstemp(prefix=".wsa-emoji-", suffix=".png", dir=body_path.parent)
                    os.close(fd)
                    masked_tmp = Path(tmp_name)
                    masked_tmp.write_bytes(windows_capture.encode_png_rgba(img_w, img_h, full_masked))
    except (OSError, ValueError):
        pane = None
        detected_emojis = []
        masked_tmp = None

    try:
        if masked_tmp is not None:
            res_masked = _run([str(binary), str(masked_tmp), "body", str(x), "discard"], timeout=OCR_TIMEOUT_SECONDS)
            if res_masked.returncode:
                raise CaptureError("私聊区域识别失败", stage="ocr", code="ocr_failed")
            body = _parse_ocr_output(res_masked.stdout)
            if retain:
                # Retain the cropped private body image (with emoji mask applied) on disk.
                scan("body", str(x), "crop")
        elif incremental is not None and not retain and pane and panel:
            scope = (title.text,x,img_w,img_h,pane,b_bottom)
            body = _changed_tail(incremental,scope,img_rgba,img_w,img_h,int(img_w*x),
                                 lambda mode:scan("body",str(x),mode))
        else:
            body = scan("body", str(x), "retain" if retain else "discard")
    finally:
        if masked_tmp is not None:
            masked_tmp.unlink(missing_ok=True)

    visible = tuple(replace(r, source="vision-right-body") if panel else r for r in body
                    if r.bbox and r.bbox_x >= x-.001 and .115 <= r.bbox_y < (1 if panel else .94))
    if detected_emojis:
        from . import emoji_vision
        visible = emoji_vision.merge_emojis_into_observations(
            visible, detected_emojis, source="vision-right-body" if panel else "vision"
        )
    if not visible:
        if on_skip:
            on_skip("empty_body")
        return None
    if pane:
        visible = _chat_text_rows(visible, x, img_w, img_h, ph, rgba=img_rgba)
        if not visible:
            if on_skip:
                on_skip("empty_body")
            return None
    if body_looks_like_group(title.text, visible, pane_left=x):
        if on_skip:
            on_skip("group")
        return None
    rows = ((search,) if search else ()) + (title,) + visible
    return OCRText("\n".join(r.text for r in rows), rows)

def recognize_crop(path, header):
    """Return stored private-region OCR in the original window coordinate system."""
    from dataclasses import replace
    from .direct import body_looks_like_group
    title, search, left, scale = header
    cw = ch = 0
    crop_path = Path(path)
    detected_emojis = []
    masked_tmp = None
    try:
        from . import emoji_vision, windows_capture
        cw, ch, crop_buf = windows_capture.decode_png_rgba(crop_path.read_bytes())
        raw_emojis, masked_crop = emoji_vision.detect_and_mask_emojis(cw, ch, crop_buf)
        if raw_emojis:
            detected_emojis = [
                emoji_vision.DetectedEmoji(
                    symbol=e.symbol,
                    confidence=e.confidence,
                    bbox_x=left + e.bbox_x * (1 - left),
                    bbox_y=0.115 + e.bbox_y * scale,
                    bbox_width=e.bbox_width * (1 - left),
                    bbox_height=e.bbox_height * scale,
                )
                for e in raw_emojis
            ]
            fd, tmp_name = tempfile.mkstemp(prefix=".wsa-crop-emoji-", suffix=".png", dir=crop_path.parent)
            os.close(fd)
            masked_tmp = Path(tmp_name)
            masked_tmp.write_bytes(windows_capture.encode_png_rgba(cw, ch, masked_crop))
    except (OSError, ValueError):
        detected_emojis = []
        masked_tmp = None

    try:
        obs_src = masked_tmp if masked_tmp is not None else crop_path
        body = tuple(replace(r, bbox_x=left+r.bbox_x*(1-left), bbox_width=r.bbox_width*(1-left),
                             bbox_y=.115+r.bbox_y*scale, bbox_height=r.bbox_height*scale,
                             source="vision-right-body" if title.source=="vision-right-validated" else r.source)
                     for r in ocr_image_observations(obs_src, body_crop=True) if r.bbox and r.text.strip())
    finally:
        if masked_tmp is not None:
            masked_tmp.unlink(missing_ok=True)

    if detected_emojis:
        from . import emoji_vision
        body = emoji_vision.merge_emojis_into_observations(
            body, detected_emojis, source="vision-right-body" if title.source == "vision-right-validated" else "vision"
        )
    if not body:
        return None
    if scale > 0 and title.bbox:
        original_h = ch / scale
        body = _chat_text_rows(body, left, cw / (1-left), original_h, title.bbox_height*original_h*3)
        if not body:
            return None
    if body_looks_like_group(title.text, body, pane_left=left):
        return None
    rows = ((search,) if search else ()) + (title,) + body
    return OCRText("\n".join(r.text for r in rows), rows)


def ocr_group_window(image_path: Path | str) -> tuple[str, float, tuple[OCRObservation, ...]] | None:
    """For a foreground WeChat group-chat window, return (group_name, pane_left, body_observations)."""
    if platform.system() == "Windows":
        from . import windows_capture
        return windows_capture.ocr_group_window_windows(image_path)
    if platform.system() != "Darwin":
        return None
    from dataclasses import replace
    from . import group_friends

    binary = ensure_ocr_helper()

    def scan(*args):
        result = _run([str(binary), str(image_path), *args], timeout=OCR_TIMEOUT_SECONDS)
        if result.returncode:
            raise CaptureError("群聊区域识别失败", stage="ocr", code="ocr_failed")
        return _parse_ocr_output(result.stdout)

    top = scan("header")
    group_name = group_friends.extract_group_name(top)
    if not group_name:
        return None

    right_rows = [r for r in top if r.source.startswith("right-") and "@" in r.source]
    if not right_rows:
        return None
    pane_left = float(right_rows[0].source.partition("@")[2])
    pane = None
    body_path = Path(image_path)
    detected_emojis = []
    masked_tmp = None
    try:
        from . import emoji_vision, windows_capture
        img_w, img_h, img_rgba = windows_capture.decode_png_rgba(body_path.read_bytes())
        pane = windows_capture.detect_chat_pane(img_w, img_h, img_rgba)
        if pane:
            px, _, _, ph = pane
            b_left = max(px, int(img_w * pane_left))
            b_bottom = windows_capture.detect_input_top(img_w, img_h, img_rgba, px, ph)
            if b_bottom is None:
                return None
            if img_w - b_left > 200 and b_bottom - ph > 120:
                cw, ch, crop_buf = windows_capture.crop_rgba(img_w, img_h, img_rgba, b_left, ph, img_w - b_left, b_bottom - ph)
                detected_emojis, masked_crop = emoji_vision.detect_and_mask_emojis(
                    cw, ch, crop_buf, crop_x=b_left, crop_y=ph, full_width=img_w, full_height=img_h
                )
                if detected_emojis:
                    full_masked = bytearray(img_rgba)
                    for row_idx in range(ch):
                        dst_off = ((ph + row_idx) * img_w + b_left) * 4
                        src_off = row_idx * cw * 4
                        full_masked[dst_off : dst_off + cw * 4] = masked_crop[src_off : src_off + cw * 4]
                    fd, tmp_name = tempfile.mkstemp(prefix=".wsa-grp-emoji-", suffix=".png", dir=body_path.parent)
                    os.close(fd)
                    masked_tmp = Path(tmp_name)
                    masked_tmp.write_bytes(windows_capture.encode_png_rgba(img_w, img_h, full_masked))
    except (OSError, ValueError):
        detected_emojis = []
        masked_tmp = None

    try:
        if masked_tmp is not None:
            res_masked = _run([str(binary), str(masked_tmp), "body", str(pane_left), "discard"], timeout=OCR_TIMEOUT_SECONDS)
            if res_masked.returncode:
                raise CaptureError("群聊正文识别失败", stage="ocr", code="ocr_failed")
            body = _parse_ocr_output(res_masked.stdout)
        else:
            body = scan("body", str(pane_left), "discard")
    finally:
        if masked_tmp is not None:
            masked_tmp.unlink(missing_ok=True)

    visible = tuple(
        replace(r, source="vision-right-body")
        for r in body
        if r.bbox and r.bbox_x >= pane_left - 0.001 and 0.115 <= r.bbox_y < 1.0
    )
    if detected_emojis:
        from . import emoji_vision
        visible = emoji_vision.merge_emojis_into_observations(
            visible, detected_emojis, source="vision-right-body"
        )
    if not visible:
        return None
    return group_name, pane_left, visible
