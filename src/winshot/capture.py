"""Offscreen Win32 window discovery, DWM shadow cropping, and PrintWindow capture."""

from __future__ import annotations

import base64
import io
import re
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from PIL import Image

from ._win32 import (
    PW_DEFAULT,
    PW_RENDERFULLCONTENT,
    SW_RESTORE,
    Rect,
    Win32Backend,
    Win32Error,
    get_default_backend,
)

ImageFormat = Literal["png", "jpeg", "webp", "bmp"]

_PIL_FORMAT_MAP: dict[str, tuple[str, str]] = {
    "png": ("PNG", ".png"),
    "jpeg": ("JPEG", ".jpg"),
    "jpg": ("JPEG", ".jpg"),
    "webp": ("WEBP", ".webp"),
    "bmp": ("BMP", ".bmp"),
}


class CaptureError(Win32Error):
    """Raised when window discovery or offscreen PrintWindow capture fails."""


class WindowNotFoundError(CaptureError):
    """Raised when no window matches the supplied HWND, title pattern, or process name."""


@dataclass(frozen=True, slots=True)
class WindowInfo:
    """Metadata describing a discovered top-level window."""

    hwnd: int
    class_name: str
    title: str
    pid: int
    process_name: str
    rect: Rect
    extended_bounds: Rect | None
    is_visible: bool
    is_minimized: bool
    is_cloaked: bool

    @property
    def width(self) -> int:
        return self.extended_bounds.width if self.extended_bounds else self.rect.width

    @property
    def height(self) -> int:
        return self.extended_bounds.height if self.extended_bounds else self.rect.height

    def to_dict(self) -> dict[str, Any]:
        return {
            "hwnd": self.hwnd,
            "class_name": self.class_name,
            "title": self.title,
            "pid": self.pid,
            "process_name": self.process_name,
            "rect": self.rect.to_dict(),
            "extended_bounds": self.extended_bounds.to_dict() if self.extended_bounds else None,
            "width": self.width,
            "height": self.height,
            "is_visible": self.is_visible,
            "is_minimized": self.is_minimized,
            "is_cloaked": self.is_cloaked,
        }


@dataclass(slots=True)
class CaptureResult:
    """Output artifact and metadata produced by capturing a window."""

    output_path: str
    format: str
    width: int
    height: int
    uncropped_size: tuple[int, int]
    crop_box: tuple[int, int, int, int] | None
    cropped_shadow: bool
    window: WindowInfo
    warnings: list[str] = field(default_factory=list)
    base64_data: str | None = None

    def to_dict(self, include_base64: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "output_path": self.output_path,
            "format": self.format,
            "width": self.width,
            "height": self.height,
            "uncropped_size": {
                "width": self.uncropped_size[0],
                "height": self.uncropped_size[1],
            },
            "crop_box": list(self.crop_box) if self.crop_box else None,
            "cropped_shadow": self.cropped_shadow,
            "window": self.window.to_dict(),
            "warnings": list(self.warnings),
        }
        if include_base64 and self.base64_data is not None:
            data["base64"] = self.base64_data
        return data


def compute_shadow_crop_box(
    window_rect: Rect,
    extended_rect: Rect | None,
) -> tuple[int, int, int, int] | None:
    """Compute a Pillow crop box stripping Windows 11 DWM invisible resize shadows.

    Maps ``DWMWA_EXTENDED_FRAME_BOUNDS`` screen coordinates into the local
    ``GetWindowRect`` bitmap space ``(0, 0, W, H)``. Returns ``None`` if
    ``extended_rect`` is missing or produces a degenerate crop region.
    """
    if extended_rect is None:
        return None
    w = window_rect.width
    h = window_rect.height
    if w <= 0 or h <= 0:
        return None

    left = max(0, extended_rect.left - window_rect.left)
    top = max(0, extended_rect.top - window_rect.top)
    right = min(w, extended_rect.right - window_rect.left)
    bottom = min(h, extended_rect.bottom - window_rect.top)

    if right <= left or bottom <= top:
        return None
    return (left, top, right, bottom)


def is_blank_image(img: Image.Image) -> bool:
    """Return True if every pixel channel in the image is uniform (e.g. solid black)."""
    extrema = img.getextrema()
    if not extrema:
        return True
    if isinstance(extrema[0], tuple):
        return all(lo == hi for lo, hi in extrema)
    return extrema[0] == extrema[1]


def _inspect_window(hwnd: int, backend: Win32Backend) -> WindowInfo:
    pid = backend.get_window_pid(hwnd)
    return WindowInfo(
        hwnd=int(hwnd),
        class_name=backend.get_class_name(hwnd),
        title=backend.get_window_text(hwnd),
        pid=pid,
        process_name=backend.get_process_name(pid),
        rect=backend.get_window_rect(hwnd),
        extended_bounds=backend.get_extended_frame_bounds(hwnd),
        is_visible=backend.is_window_visible(hwnd),
        is_minimized=backend.is_iconic(hwnd),
        is_cloaked=backend.is_window_cloaked(hwnd),
    )


def list_windows(
    filter_class: str | None = None,
    filter_title: str | None = None,
    visible_only: bool = True,
    include_cloaked: bool = False,
    backend: Win32Backend | None = None,
) -> list[WindowInfo]:
    """Enumerate top-level desktop windows with bounds and process metadata."""
    be = backend or get_default_backend()
    be.ensure_dpi_aware()

    class_needle = filter_class.lower() if filter_class else None
    title_needle = filter_title.lower() if filter_title else None

    results: list[WindowInfo] = []
    for hwnd in be.enum_windows():
        if visible_only and not be.is_window_visible(hwnd):
            continue
        cloaked = be.is_window_cloaked(hwnd)
        if visible_only and not include_cloaked and cloaked:
            continue

        class_name = be.get_class_name(hwnd)
        if class_needle and class_needle not in class_name.lower():
            continue

        title = be.get_window_text(hwnd)
        if title_needle and title_needle not in title.lower():
            continue

        try:
            rect = be.get_window_rect(hwnd)
        except Win32Error:
            continue

        pid = be.get_window_pid(hwnd)
        results.append(
            WindowInfo(
                hwnd=int(hwnd),
                class_name=class_name,
                title=title,
                pid=pid,
                process_name=be.get_process_name(pid),
                rect=rect,
                extended_bounds=be.get_extended_frame_bounds(hwnd),
                is_visible=be.is_window_visible(hwnd),
                is_minimized=be.is_iconic(hwnd),
                is_cloaked=cloaked,
            )
        )

    results.sort(key=lambda w: (w.process_name.lower(), w.title.lower(), w.hwnd))
    return results


def _normalize_process_target(name: str) -> str:
    return name.strip().lower().removesuffix(".exe")


def resolve_target_window(
    hwnd: int | None = None,
    title_pattern: str | None = None,
    process_name: str | None = None,
    backend: Win32Backend | None = None,
) -> WindowInfo:
    """Resolve a target window from ``hwnd``, regex ``title_pattern``, or ``process_name``."""
    be = backend or get_default_backend()
    be.ensure_dpi_aware()

    if hwnd is None and not title_pattern and not process_name:
        raise CaptureError(
            "Provide at least one target selector: 'hwnd', 'title_pattern', or 'process_name'."
        )

    if hwnd is not None:
        if not be.is_window(hwnd):
            raise WindowNotFoundError(f"Window HWND {hwnd} does not exist or has closed.")
        return _inspect_window(hwnd, be)

    regex: re.Pattern[str] | None = None
    if title_pattern:
        try:
            regex = re.compile(title_pattern, re.IGNORECASE)
        except re.error as exc:
            raise CaptureError(f"Invalid title_pattern regex {title_pattern!r}: {exc}") from exc

    proc_needle = _normalize_process_target(process_name) if process_name else None
    candidates = list_windows(visible_only=True, include_cloaked=False, backend=be)
    matched: list[WindowInfo] = []
    for win in candidates:
        if regex and not regex.search(win.title):
            continue
        if proc_needle and _normalize_process_target(win.process_name) != proc_needle:
            continue
        if win.width <= 0 or win.height <= 0:
            if not win.is_minimized:
                continue
        matched.append(win)

    if not matched:
        sample = [
            f"{w.process_name or '?'} ({w.class_name}): {w.title!r}"
            for w in candidates[:6]
            if w.title
        ]
        hint = f" Visible examples: {'; '.join(sample)}" if sample else ""
        raise WindowNotFoundError(
            f"No matching window found (title_pattern={title_pattern!r}, "
            f"process_name={process_name!r}).{hint}"
        )

    # Prefer non-minimized windows, then largest area.
    matched.sort(key=lambda w: (not w.is_minimized, w.width * w.height), reverse=True)
    return matched[0]


def capture_window_image(
    hwnd: int,
    *,
    crop_shadow: bool = True,
    restore_minimized: bool = True,
    backend: Win32Backend | None = None,
) -> tuple[Image.Image, WindowInfo, list[str], tuple[int, int], tuple[int, int, int, int] | None]:
    """Capture an offscreen ``PIL.Image.Image`` of ``hwnd`` via ``PrintWindow``."""
    be = backend or get_default_backend()
    be.ensure_dpi_aware()

    if not be.is_window(hwnd):
        raise WindowNotFoundError(f"Window HWND {hwnd} is no longer valid.")

    warnings: list[str] = []
    if be.is_iconic(hwnd):
        if not restore_minimized:
            raise CaptureError(
                f"Window HWND {hwnd} is minimized (IsIconic=True). "
                "Restore it or pass restore_minimized=True to auto-restore before capture."
            )
        be.show_window(hwnd, SW_RESTORE)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if not be.is_iconic(hwnd):
                r = be.get_window_rect(hwnd)
                if r.width > 0 and r.height > 0:
                    break
            time.sleep(0.05)
        warnings.append(
            "Window was minimized (IsIconic) and automatically restored before capture."
        )

    info = _inspect_window(hwnd, be)
    w, h = info.rect.width, info.rect.height
    if w <= 0 or h <= 0:
        raise CaptureError(
            f"Window HWND {hwnd} has non-positive dimensions ({w}x{h}); cannot allocate bitmap."
        )

    hdc = be.get_dc(0)
    if not hdc:
        raise CaptureError("GetDC(0) returned null handle.")

    mem_dc = 0
    bmp = 0
    old_obj = 0
    try:
        mem_dc = be.create_compatible_dc(hdc)
        if not mem_dc:
            raise CaptureError("CreateCompatibleDC failed.")
        bmp = be.create_compatible_bitmap(hdc, w, h)
        if not bmp:
            raise CaptureError(f"CreateCompatibleBitmap({w}, {h}) failed.")
        old_obj = be.select_object(mem_dc, bmp)

        ok = be.print_window(hwnd, mem_dc, PW_RENDERFULLCONTENT)
        if not ok:
            ok = be.print_window(hwnd, mem_dc, PW_DEFAULT)
            if ok:
                warnings.append(
                    "PW_RENDERFULLCONTENT failed; fell back to standard PrintWindow flags=0."
                )
        if not ok:
            raise CaptureError(f"PrintWindow failed for HWND {hwnd} ({info.class_name}).")

        raw_bgra = be.get_dibits_bgra(mem_dc, bmp, w, h)
    finally:
        if mem_dc and old_obj:
            be.select_object(mem_dc, old_obj)
        if bmp:
            be.delete_object(bmp)
        if mem_dc:
            be.delete_dc(mem_dc)
        be.release_dc(0, hdc)

    expected_len = w * h * 4
    if len(raw_bgra) != expected_len:
        raise CaptureError(
            f"GetDIBits returned {len(raw_bgra)} bytes, expected {expected_len} for {w}x{h}."
        )

    img = Image.frombuffer("RGBA", (w, h), raw_bgra, "raw", "BGRA", 0, 1).convert("RGB")
    uncropped_size = (w, h)

    crop_box: tuple[int, int, int, int] | None = None
    if crop_shadow:
        crop_box = compute_shadow_crop_box(info.rect, info.extended_bounds)
        if crop_box is not None and crop_box != (0, 0, w, h):
            img = img.crop(crop_box)
        elif info.extended_bounds is not None and crop_box is None:
            warnings.append(
                "DWM extended frame bounds were degenerate; kept uncropped window rect."
            )

    if is_blank_image(img):
        warnings.append(
            "Captured image appears uniform/blank; the target window may use DRM protection, "
            "an un-presented GPU swapchain, or still be initializing."
        )

    return img, info, warnings, uncropped_size, crop_box


def resolve_output_path(output_path: str | Path | None, fmt: str, prefix: str = "winshot") -> Path:
    """Resolve and prepare output file path, defaulting to the system temp ``winshot`` folder."""
    fmt_key = fmt.lower()
    if fmt_key not in _PIL_FORMAT_MAP:
        supported = ", ".join(sorted(_PIL_FORMAT_MAP))
        raise CaptureError(f"Unsupported image format {fmt!r}. Supported: {supported}.")
    _, default_ext = _PIL_FORMAT_MAP[fmt_key]

    if output_path is not None:
        path = Path(output_path).expanduser()
        if not path.suffix:
            path = path.with_suffix(default_ext)
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        path = Path(tempfile.gettempdir()) / "winshot" / f"{prefix}_{stamp}{default_ext}"

    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def encode_image_base64(img: Image.Image, fmt: str) -> str:
    """Encode a Pillow image into a base64 string using the requested format."""
    pil_fmt, _ = _PIL_FORMAT_MAP[fmt.lower()]
    buf = io.BytesIO()
    img.save(buf, format=pil_fmt)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def capture_window(
    hwnd: int | None = None,
    title_pattern: str | None = None,
    process_name: str | None = None,
    output_path: str | Path | None = None,
    crop_shadow: bool = True,
    format: str = "png",
    restore_minimized: bool = True,
    include_base64: bool = False,
    backend: Win32Backend | None = None,
) -> CaptureResult:
    """Find a window, capture it offscreen via ``PrintWindow``, and save to disk."""
    fmt_key = format.lower()
    if fmt_key not in _PIL_FORMAT_MAP:
        supported = ", ".join(sorted(_PIL_FORMAT_MAP))
        raise CaptureError(f"Unsupported image format {format!r}. Supported: {supported}.")

    pil_fmt, _ = _PIL_FORMAT_MAP[fmt_key]
    target = resolve_target_window(
        hwnd=hwnd,
        title_pattern=title_pattern,
        process_name=process_name,
        backend=backend,
    )

    img, info, warnings, uncropped_size, crop_box = capture_window_image(
        target.hwnd,
        crop_shadow=crop_shadow,
        restore_minimized=restore_minimized,
        backend=backend,
    )

    resolved_path = resolve_output_path(output_path, fmt_key, prefix="winshot")
    img.save(resolved_path, format=pil_fmt)

    b64 = encode_image_base64(img, fmt_key) if include_base64 else None
    normalized_fmt = "jpeg" if fmt_key == "jpg" else fmt_key

    return CaptureResult(
        output_path=str(resolved_path.resolve()),
        format=normalized_fmt,
        width=img.width,
        height=img.height,
        uncropped_size=uncropped_size,
        crop_box=crop_box,
        cropped_shadow=crop_box is not None,
        window=info,
        warnings=warnings,
        base64_data=b64,
    )
