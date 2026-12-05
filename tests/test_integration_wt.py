"""Live Windows 11 Win32 & Windows Terminal integration smoke tests."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import shutil
import sys
from pathlib import Path

import pytest
from PIL import Image

from winshot._win32 import get_default_backend
from winshot.capture import capture_window, is_blank_image, list_windows
from winshot.terminal import get_wt_windows, run_in_terminal_and_capture


def _current_desktop_name() -> str:
    if sys.platform != "win32":
        return ""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    hdesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
    buf = ctypes.create_unicode_buffer(256)
    needed = wintypes.DWORD(0)
    if user32.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
        return buf.value
    return ""


@pytest.mark.integration
def test_live_win32_window_printwindow_capture(tmp_path: Path) -> None:
    if sys.platform != "win32":
        pytest.skip("Integration test requires Windows.")

    import tkinter as tk

    root = tk.Tk()
    root.title("winshot_live_smoke_window")
    root.geometry("360x200+40+40")
    tk.Label(
        root,
        text="WinShot Live Offscreen Capture",
        bg="#102a43",
        fg="#f0f4f8",
        font=("Consolas", 13),
    ).pack(expand=True, fill="both")
    root.update()

    try:
        matches = list_windows(filter_title="winshot_live_smoke_window")
        assert len(matches) == 1
        out_png = tmp_path / "win32_smoke.png"
        res = capture_window(hwnd=matches[0].hwnd, output_path=out_png, crop_shadow=True)
        assert out_png.exists()
        assert res.width >= 300
        assert res.height >= 150
        with Image.open(out_png) as img:
            assert img.format == "PNG"
            assert not is_blank_image(img)
    finally:
        root.destroy()


@pytest.mark.integration
def test_live_windows_terminal_capture_and_cleanup(tmp_path: Path) -> None:
    if sys.platform != "win32":
        pytest.skip("Integration test requires Windows.")
    if shutil.which("wt.exe") is None:
        pytest.skip("Windows Terminal (wt.exe) is not installed on PATH.")

    desktop = _current_desktop_name()
    if desktop and desktop.lower() != "default":
        pytest.skip(
            f"Runner is on isolated Windows desktop {desktop!r}; MSIX wt.exe spawns on 'Default'."
        )

    backend = get_default_backend()
    before_wt = get_wt_windows(backend)

    out_png = tmp_path / "live_smoke.png"
    result = run_in_terminal_and_capture(
        commands=[
            "Write-Output 'winshot-live-smoke-ok'",
            "Get-Date -Format 'yyyy-MM-dd HH:mm:ss'",
        ],
        profile="Windows PowerShell",
        cols=100,
        rows=24,
        timeout_seconds=25.0,
        settle_ms=400,
        output_path=str(out_png),
    )

    assert out_png.exists()
    assert result.capture.width >= 400
    assert result.capture.height >= 200
    with Image.open(out_png) as img:
        assert img.format == "PNG"
        assert not is_blank_image(img)

    # Confirm our spawned window closed and no extra WT windows leaked.
    after_wt = get_wt_windows(backend)
    assert after_wt == before_wt
