"""Offline OCR for Windows using the built-in WinRT Windows.Media.Ocr engine.

Uses Windows PowerShell 5.1 (bundled with Windows 10/11) via reflection on
System.WindowsRuntimeSystemExtensions.AsTask so no C# compilation, .NET SDK,
pip package or network service is required. PowerShell emits ASCII JSON lines
with pixel-space rects on the OCR bitmap; Python converts them to the shared
OCRObservation contract (normalized 0..1 coordinates, origin at bottom-left).
"""
from __future__ import annotations

from math import isfinite
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .observations import OCRObservation, normalize_observations
from .ocr import CaptureError


WINDOWS_OCR_TIMEOUT_SECONDS = 90
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}
LANGUAGE_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{1,34}$")

NO_ENGINE_EXIT = 10
DECODE_EXIT = 11
RECOGNIZE_EXIT = 12
BAD_LANG_EXIT = 13

POWERSHELL_SCRIPT = r"""param(
    [Parameter(Mandatory = $true)][string]$ImagePath,
    [Parameter(Mandatory = $false)][string]$Language = ''
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding -ArgumentList $false

function Invoke-AsTask {
    param(
        [Parameter(Mandatory = $true)]$Operation,
        [Parameter(Mandatory = $true)][Type]$ResultType
    )
    $m = $script:asTaskGeneric.MakeGenericMethod($ResultType)
    $arr = New-Object 'object[]' 1
    $arr[0] = $Operation
    $task = $m.Invoke($null, $arr)
    $task.Wait()
    return $task.Result
}

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime -ErrorAction Stop
    $extType = [Type]::GetType('System.WindowsRuntimeSystemExtensions, System.Runtime.WindowsRuntime', $false)
    if ($null -eq $extType) { exit 10 }
    $candidates = @($extType.GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -like 'IAsyncOperation*'
    })
    if ($candidates.Count -lt 1) { exit 10 }
    $script:asTaskGeneric = $candidates[0]

    $ocrEngineType = [Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime]
    $storageFileType = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
    $openModeType = [Windows.Storage.FileAccessMode, Windows.Storage, ContentType=WindowsRuntime]
    $bitmapDecoderType = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $streamType = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]
    $swType = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $ocrResultType = [Windows.Media.Ocr.OcrResult, Windows.Media.Ocr, ContentType=WindowsRuntime]
} catch {
    exit 10
}

$engine = $null
try {
    if ($Language -ne '') {
        if ($Language -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{1,34}$') { exit 13 }
        $engine = $ocrEngineType::TryCreateFromLanguage($Language)
    } else {
        $engine = $ocrEngineType::TryCreateFromUserProfileLanguages()
        if ($null -eq $engine) { $engine = $ocrEngineType::TryCreateFromLanguage('zh-Hans-CN') }
        if ($null -eq $engine) { $engine = $ocrEngineType::TryCreateFromLanguage('en-US') }
    }
} catch {
    exit 10
}
if ($null -eq $engine) { exit 10 }

$stream = $null
$bitmap = $null
try {
    $file = Invoke-AsTask ($storageFileType::GetFileFromPathAsync($ImagePath)) $storageFileType
    $readMode = [Enum]::Parse($openModeType, 'Read')
    $stream = Invoke-AsTask ($file.OpenAsync($readMode)) $streamType
    $decoder = Invoke-AsTask ($bitmapDecoderType::CreateAsync($stream)) $bitmapDecoderType
} catch {
    exit 11
}

try {
    $maxDim = [int]$ocrEngineType::MaxImageDimension
    $w0 = [int]$decoder.PixelWidth
    $h0 = [int]$decoder.PixelHeight
    if ($w0 -le 0 -or $h0 -le 0) { exit 11 }

    $pixFmtType = [Windows.Graphics.Imaging.BitmapPixelFormat, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $alphaType = [Windows.Graphics.Imaging.BitmapAlphaMode, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $bgra8 = [Enum]::Parse($pixFmtType, 'Bgra8')
    $premul = [Enum]::Parse($alphaType, 'Premultiplied')
    $scale = 1.0
    if ($maxDim -gt 0 -and [Math]::Max($w0, $h0) -gt $maxDim) {
        $scale = [double]$maxDim / [double][Math]::Max($w0, $h0)
    }
    if ($scale -lt 1.0) {
        $sw = [uint32][Math]::Max(1, [int][Math]::Round($w0 * $scale))
        $sh = [uint32][Math]::Max(1, [int][Math]::Round($h0 * $scale))
        $tfType = [Windows.Graphics.Imaging.BitmapTransform, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
        $transform = $tfType::new()
        $transform.ScaledWidth = $sw
        $transform.ScaledHeight = $sh
        $transform.InterpolationMode = [Enum]::Parse([Windows.Graphics.Imaging.BitmapInterpolationMode, Windows.Graphics.Imaging, ContentType=WindowsRuntime], 'Fant')
        $exifIgnore = [Enum]::Parse([Windows.Graphics.Imaging.ExifOrientationMode, Windows.Graphics.Imaging, ContentType=WindowsRuntime], 'IgnoreExifOrientation')
        $noColor = [Enum]::Parse([Windows.Graphics.Imaging.ColorManagementMode, Windows.Graphics.Imaging, ContentType=WindowsRuntime], 'DoNotColorManage')
        $bitmap = Invoke-AsTask ($decoder.GetSoftwareBitmapAsync($bgra8, $premul, $transform, $exifIgnore, $noColor)) $swType
    } else {
        $bitmap = Invoke-AsTask ($decoder.GetSoftwareBitmapAsync($bgra8, $premul)) $swType
    }
} catch {
    exit 11
}

try {
    $ocr = Invoke-AsTask ($engine.RecognizeAsync($bitmap)) $ocrResultType
    $rows = New-Object System.Collections.ArrayList
    $bw = [double]$bitmap.PixelWidth
    $bh = [double]$bitmap.PixelHeight
    foreach ($line in $ocr.Lines) {
        $lineText = ([string]$line.Text).Trim()
        if ($lineText.Length -eq 0) { continue }
        $minX = [double]::PositiveInfinity
        $minY = [double]::PositiveInfinity
        $maxX = [double]::NegativeInfinity
        $maxY = [double]::NegativeInfinity
        $wordCount = 0
        foreach ($w in $line.Words) {
            $r = $w.BoundingRect
            $rx = [double]$r.X
            $ry = [double]$r.Y
            $rw = [double]$r.Width
            $rh = [double]$r.Height
            if ($rx -lt $minX) { $minX = $rx }
            if ($ry -lt $minY) { $minY = $ry }
            if (($rx + $rw) -gt $maxX) { $maxX = $rx + $rw }
            if (($ry + $rh) -gt $maxY) { $maxY = $ry + $rh }
            $wordCount++
        }
        if ($wordCount -eq 0 -or $maxX -le $minX -or $maxY -le $minY) { continue }
        $item = [ordered]@{
            text = $lineText
            x = $minX
            y_top = $minY
            w = ($maxX - $minX)
            h = ($maxY - $minY)
            iw = $bw
            ih = $bh
        }
        [void]$rows.Add($item)
    }
    foreach ($item in $rows) {
        $jsonLine = $item | ConvertTo-Json -Compress -Depth 5
        [Console]::Out.WriteLine($jsonLine)
    }
} catch {
    exit 12
} finally {
    if ($null -ne $bitmap) { $bitmap.Dispose() }
    if ($null -ne $stream) { $stream.Dispose() }
}
exit 0
"""


def powershell_executable() -> str:
    """Return Windows PowerShell 5.1 path (ships in-box with Windows)."""
    windir = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    if windir:
        candidate = Path(windir) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("powershell.exe") or shutil.which("powershell")
    if found:
        return found
    raise CaptureError("未找到 Windows 系统自带的 Windows PowerShell（powershell.exe），无法调用系统离线 OCR。")


def parse_windows_ocr_output(output: bytes | str) -> tuple[OCRObservation, ...]:
    """Convert pixel-rect JSON lines from PowerShell into normalized OCRObservations."""
    text = output.decode("utf-8", errors="replace") if isinstance(output, (bytes, bytearray)) else str(output)
    text = text.lstrip("\ufeff").strip()
    if not text:
        return ()
    payloads: list = []
    if text.startswith("["):
        try:
            data = json.loads(text)
            if isinstance(data, list):
                payloads = data
        except json.JSONDecodeError:
            payloads = []
    else:
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                payloads.append(item)

    parsed: list[OCRObservation] = []
    for item in payloads:
        t = str(item.get("text") or "").strip()
        if not t:
            continue
        try:
            x, y_top, w, h = (float(item[k]) for k in ("x", "y_top", "w", "h"))
            iw, ih = float(item["iw"]), float(item["ih"])
        except (KeyError, TypeError, ValueError):
            continue
        if not all(isfinite(v) for v in (x, y_top, w, h, iw, ih)) or iw <= 0 or ih <= 0:
            continue
        bx = min(max(x / iw, 0.0), 1.0)
        top_norm = min(max(y_top / ih, 0.0), 1.0)
        bw = min(max(w / iw, 0.0), 1.0 - bx)
        bh = min(max(h / ih, 0.0), 1.0 - top_norm)
        by = max(0.0, min(1.0, 1.0 - top_norm - bh))
        parsed.append(OCRObservation(
            text=t, confidence=None,
            bbox_x=round(bx, 6), bbox_y=round(by, 6),
            bbox_width=round(bw, 6), bbox_height=round(bh, 6),
            source="windows-ocr",
        ))

    parsed.sort(key=lambda o: (-(o.bbox_y + o.bbox_height / 2), o.bbox_x))
    return normalize_observations(parsed, source="windows-ocr")


def run_powershell(script_text: str, args: list[str], *, timeout: int, executable: str | None = None) -> subprocess.CompletedProcess:
    """Write UTF-8-BOM .ps1 (PS 5.1 reads BOM-less files as ANSI) and run without shell."""
    ps = executable or powershell_executable()
    with tempfile.TemporaryDirectory(prefix="wsa-win-ps-") as td:
        script_path = Path(td) / "helper.ps1"
        script_path.write_bytes(b"\xef\xbb\xbf" + script_text.encode("utf-8"))
        argv = [ps, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-File", str(script_path), *args]
        try:
            return subprocess.run(argv, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise CaptureError(f"Windows PowerShell 离线任务超时（{timeout} 秒），已终止。") from exc
        except OSError as exc:
            raise CaptureError(f"无法启动 Windows PowerShell：{exc}") from exc


def ocr_image_observations(
    image_path: Path | str,
    *,
    language: str | None = None,
    timeout: int = WINDOWS_OCR_TIMEOUT_SECONDS,
    executable: str | None = None,
) -> tuple[OCRObservation, ...]:
    p = Path(image_path).expanduser()
    if p.is_symlink():
        raise ValueError("OCR 图片路径不能是符号链接。")
    rp = p.resolve()
    if not rp.is_file() or rp.suffix.lower() not in IMAGE_SUFFIXES:
        raise ValueError("请提供有效的本地图片文件（png/jpg/jpeg/bmp/webp/tif）。")

    lang = language if language is not None else (os.environ.get("WSA_OCR_LANGUAGE") or "").strip()
    lang = lang.strip()
    if lang and not LANGUAGE_TAG_RE.fullmatch(lang):
        raise ValueError("OCR 语言标签格式不正确（如 zh-Hans-CN）。")

    args = ["-ImagePath", str(rp)]
    if lang:
        args += ["-Language", lang]
    try:
        result = run_powershell(POWERSHELL_SCRIPT, args, timeout=timeout, executable=executable)
    except CaptureError:
        raise
    except subprocess.TimeoutExpired as exc:
        raise CaptureError(f"Windows 离线 OCR 超时（{timeout} 秒）。") from exc

    code = result.returncode
    if code == NO_ENGINE_EXIT:
        raise CaptureError(
            "未找到可用的 Windows 离线 OCR 语言引擎。请在「设置 → 时间和语言 → 语言和区域」"
            "为中文（简体）或目标语言安装“光学字符识别 (OCR)”可选功能后重试，"
            "也可通过环境变量 WSA_OCR_LANGUAGE（如 zh-Hans-CN）指定已安装语言。"
        )
    if code == DECODE_EXIT:
        raise CaptureError("Windows 离线 OCR 无法解码该图片，请改用 PNG 或 JPG 截图。")
    if code == RECOGNIZE_EXIT:
        raise CaptureError("Windows 离线 OCR 识别过程失败，请重试或检查图片内容。")
    if code == BAD_LANG_EXIT:
        raise ValueError("指定的 OCR 语言标签无效或未安装。")
    if code != 0:
        stderr = (result.stderr or b"").decode("utf-8", errors="replace").strip()[-200:] if isinstance(result.stderr, (bytes, bytearray)) else str(result.stderr or "")[-200:]
        raise CaptureError(f"Windows 离线 OCR 进程异常退出（代码 {code}）{('：' + stderr) if stderr else ''}。")

    return parse_windows_ocr_output(result.stdout)


POWERSHELL_BATCH_SCRIPT = r"""param(
    [Parameter(Mandatory = $true)][string]$ManifestPath,
    [Parameter(Mandatory = $false)][string]$Language = ''
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding -ArgumentList $false

function Invoke-AsTask {
    param(
        [Parameter(Mandatory = $true)]$Operation,
        [Parameter(Mandatory = $true)][Type]$ResultType
    )
    $m = $script:asTaskGeneric.MakeGenericMethod($ResultType)
    $arr = New-Object 'object[]' 1
    $arr[0] = $Operation
    $task = $m.Invoke($null, $arr)
    $task.Wait()
    return $task.Result
}

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime -ErrorAction Stop
    $extType = [Type]::GetType('System.WindowsRuntimeSystemExtensions, System.Runtime.WindowsRuntime', $false)
    if ($null -eq $extType) { exit 10 }
    $candidates = @($extType.GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -like 'IAsyncOperation*'
    })
    if ($candidates.Count -lt 1) { exit 10 }
    $script:asTaskGeneric = $candidates[0]

    $ocrEngineType = [Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime]
    $storageFileType = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
    $openModeType = [Windows.Storage.FileAccessMode, Windows.Storage, ContentType=WindowsRuntime]
    $bitmapDecoderType = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $streamType = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]
    $swType = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $ocrResultType = [Windows.Media.Ocr.OcrResult, Windows.Media.Ocr, ContentType=WindowsRuntime]
    $pixFmtType = [Windows.Graphics.Imaging.BitmapPixelFormat, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $alphaType = [Windows.Graphics.Imaging.BitmapAlphaMode, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $bgra8 = [Enum]::Parse($pixFmtType, 'Bgra8')
    $premul = [Enum]::Parse($alphaType, 'Premultiplied')
    $readMode = [Enum]::Parse($openModeType, 'Read')
} catch {
    exit 10
}

$engine = $null
try {
    if ($Language -ne '') {
        if ($Language -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{1,34}$') { exit 13 }
        $engine = $ocrEngineType::TryCreateFromLanguage($Language)
    } else {
        $engine = $ocrEngineType::TryCreateFromUserProfileLanguages()
        if ($null -eq $engine) { $engine = $ocrEngineType::TryCreateFromLanguage('zh-Hans-CN') }
        if ($null -eq $engine) { $engine = $ocrEngineType::TryCreateFromLanguage('en-US') }
    }
} catch {
    exit 10
}
if ($null -eq $engine) { exit 10 }

$entries = @(Get-Content -Raw -Encoding UTF8 -Path $ManifestPath | ConvertFrom-Json)
$maxDim = [int]$ocrEngineType::MaxImageDimension

foreach ($entry in $entries) {
    $entryKey = [string]$entry.key
    $imgPath = [string]$entry.path
    $stream = $null
    $bitmap = $null
    try {
        $file = Invoke-AsTask ($storageFileType::GetFileFromPathAsync($imgPath)) $storageFileType
        $stream = Invoke-AsTask ($file.OpenAsync($readMode)) $streamType
        $decoder = Invoke-AsTask ($bitmapDecoderType::CreateAsync($stream)) $bitmapDecoderType
        $w0 = [int]$decoder.PixelWidth
        $h0 = [int]$decoder.PixelHeight
        if ($w0 -le 0 -or $h0 -le 0) { continue }
        $scale = 1.0
        if ($maxDim -gt 0 -and [Math]::Max($w0, $h0) -gt $maxDim) {
            $scale = [double]$maxDim / [double][Math]::Max($w0, $h0)
        }
        if ($scale -lt 1.0) {
            $sw = [uint32][Math]::Max(1, [int][Math]::Round($w0 * $scale))
            $sh = [uint32][Math]::Max(1, [int][Math]::Round($h0 * $scale))
            $tfType = [Windows.Graphics.Imaging.BitmapTransform, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
            $transform = $tfType::new()
            $transform.ScaledWidth = $sw
            $transform.ScaledHeight = $sh
            $transform.InterpolationMode = [Enum]::Parse([Windows.Graphics.Imaging.BitmapInterpolationMode, Windows.Graphics.Imaging, ContentType=WindowsRuntime], 'Fant')
            $exifIgnore = [Enum]::Parse([Windows.Graphics.Imaging.ExifOrientationMode, Windows.Graphics.Imaging, ContentType=WindowsRuntime], 'IgnoreExifOrientation')
            $noColor = [Enum]::Parse([Windows.Graphics.Imaging.ColorManagementMode, Windows.Graphics.Imaging, ContentType=WindowsRuntime], 'DoNotColorManage')
            $bitmap = Invoke-AsTask ($decoder.GetSoftwareBitmapAsync($bgra8, $premul, $transform, $exifIgnore, $noColor)) $swType
        } else {
            $bitmap = Invoke-AsTask ($decoder.GetSoftwareBitmapAsync($bgra8, $premul)) $swType
        }
        $ocr = Invoke-AsTask ($engine.RecognizeAsync($bitmap)) $ocrResultType
        $bw = [double]$bitmap.PixelWidth
        $bh = [double]$bitmap.PixelHeight
        foreach ($line in $ocr.Lines) {
            $lineText = ([string]$line.Text).Trim()
            if ($lineText.Length -eq 0) { continue }
            $minX = [double]::PositiveInfinity
            $minY = [double]::PositiveInfinity
            $maxX = [double]::NegativeInfinity
            $maxY = [double]::NegativeInfinity
            $wordCount = 0
            foreach ($w in $line.Words) {
                $r = $w.BoundingRect
                $rx = [double]$r.X
                $ry = [double]$r.Y
                $rw = [double]$r.Width
                $rh = [double]$r.Height
                if ($rx -lt $minX) { $minX = $rx }
                if ($ry -lt $minY) { $minY = $ry }
                if (($rx + $rw) -gt $maxX) { $maxX = $rx + $rw }
                if (($ry + $rh) -gt $maxY) { $maxY = $ry + $rh }
                $wordCount++
            }
            if ($wordCount -eq 0 -or $maxX -le $minX -or $maxY -le $minY) { continue }
            $item = [ordered]@{
                key = $entryKey
                text = $lineText
                x = $minX
                y_top = $minY
                w = ($maxX - $minX)
                h = ($maxY - $minY)
                iw = $bw
                ih = $bh
            }
            $jsonLine = $item | ConvertTo-Json -Compress -Depth 5
            [Console]::Out.WriteLine($jsonLine)
        }
    } catch {
        continue
    } finally {
        if ($null -ne $bitmap) { $bitmap.Dispose() }
        if ($null -ne $stream) { $stream.Dispose() }
    }
}
exit 0
"""


def parse_windows_ocr_batch_output(output: bytes | str, keys: list[str] | tuple[str, ...]) -> dict[str, tuple[OCRObservation, ...]]:
    """Parse keyed JSON lines from a batch PowerShell OCR run."""
    text = output.decode("utf-8", errors="replace") if isinstance(output, (bytes, bytearray)) else str(output)
    text = text.lstrip("\ufeff").strip()
    grouped: dict[str, list[str]] = {k: [] for k in keys}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict) and isinstance(item.get("key"), str) and item["key"] in grouped:
            grouped[item["key"]].append(line)
    return {k: parse_windows_ocr_output("\n".join(lines)) for k, lines in grouped.items()}


def ocr_batch_observations(
    image_paths: dict[str, Path | str],
    *,
    language: str | None = None,
    timeout: int = WINDOWS_OCR_TIMEOUT_SECONDS,
    executable: str | None = None,
) -> dict[str, tuple[OCRObservation, ...]]:
    """Run Windows WinRT OCR on multiple images in one PowerShell process, reusing $engine."""
    if not image_paths:
        return {}
    manifest: list[dict[str, str]] = []
    keys: list[str] = []
    for key, raw_path in image_paths.items():
        p = Path(raw_path).expanduser()
        if p.is_symlink():
            raise ValueError("OCR 图片路径不能是符号链接。")
        rp = p.resolve()
        if not rp.is_file() or rp.suffix.lower() not in IMAGE_SUFFIXES:
            raise ValueError("请提供有效的本地图片文件（png/jpg/jpeg/bmp/webp/tif）。")
        manifest.append({"key": str(key), "path": str(rp)})
        keys.append(str(key))

    lang = language if language is not None else (os.environ.get("WSA_OCR_LANGUAGE") or "").strip()
    lang = lang.strip()
    if lang and not LANGUAGE_TAG_RE.fullmatch(lang):
        raise ValueError("OCR 语言标签格式不正确（如 zh-Hans-CN）。")

    with tempfile.TemporaryDirectory(prefix="wsa-win-batch-") as td:
        manifest_path = Path(td) / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        args = ["-ManifestPath", str(manifest_path)]
        if lang:
            args += ["-Language", lang]
        try:
            result = run_powershell(POWERSHELL_BATCH_SCRIPT, args, timeout=timeout, executable=executable)
        except CaptureError:
            raise
        except subprocess.TimeoutExpired as exc:
            raise CaptureError(f"Windows 离线 OCR 批量识别超时（{timeout} 秒）。") from exc

    code = result.returncode
    if code == NO_ENGINE_EXIT:
        raise CaptureError(
            "未找到可用的 Windows 离线 OCR 语言引擎。请在「设置 → 时间和语言 → 语言和区域」"
            "为中文（简体）或目标语言安装“光学字符识别 (OCR)”可选功能后重试，"
            "也可通过环境变量 WSA_OCR_LANGUAGE（如 zh-Hans-CN）指定已安装语言。"
        )
    if code == BAD_LANG_EXIT:
        raise ValueError("指定的 OCR 语言标签无效或未安装。")
    if code != 0:
        stderr = (result.stderr or b"").decode("utf-8", errors="replace").strip()[-200:] if isinstance(result.stderr, (bytes, bytearray)) else str(result.stderr or "")[-200:]
        raise CaptureError(f"Windows 离线 OCR 进程异常退出（代码 {code}）{('：' + stderr) if stderr else ''}。")

    return parse_windows_ocr_batch_output(result.stdout, keys)
