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
from winshot.terminal import (
    SplitPaneConfig,
    capture_terminal_session,
    close_terminal_session,
    get_wt_windows,
    open_terminal_session,
    read_terminal_session_text,
    run_in_terminal_and_capture,
    send_terminal_input,
)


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


@pytest.mark.integration
def test_live_terminal_session_split_and_interactive_send(tmp_path: Path) -> None:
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

    opened = open_terminal_session(
        profile="Windows PowerShell",
        cols=110,
        rows=28,
        split_pane=SplitPaneConfig(direction="vertical", ratio=0.5),
        timeout_seconds=25.0,
        settle_ms=350,
    )
    sid = opened.session.session_id
    try:
        send_primary = send_terminal_input(
            sid,
            text="Write-Output 'primary-pane-ok'",
            pane="primary",
            wait_mode="idle",
            capture=False,
        )
        assert send_primary.pane == "primary"

        out_png = tmp_path / "session_split.png"
        send_split = send_terminal_input(
            sid,
            text="Write-Output 'split-pane-ok'",
            pane="split",
            wait_mode="idle",
            output_path=str(out_png),
        )
        assert send_split.pane == "split"
        assert send_split.panes_text is not None
        assert "primary-pane-ok" in send_split.panes_text.get("primary", "")
        assert "split-pane-ok" in send_split.panes_text.get("split", "")
        assert out_png.exists()

        read_res = read_terminal_session_text(sid, pane="split")
        assert "split-pane-ok" in read_res.panes_text.get("split", "")

        cap_png = tmp_path / "session_cap.png"
        cap = capture_terminal_session(sid, output_path=str(cap_png))
        assert cap_png.exists()
        assert cap.capture.width >= 400
        with Image.open(cap_png) as img:
            assert not is_blank_image(img)
    finally:
        closed = close_terminal_session(sid)
        assert closed.closed is True

    after_wt = get_wt_windows(backend)
    assert after_wt == before_wt
