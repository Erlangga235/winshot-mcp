"""Unit tests for Win32 window discovery, DWM shadow crop math, and PrintWindow capture."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from PIL import Image

from winshot._win32 import SW_RESTORE, ProcessInfo, Rect
from winshot.capture import (
    CaptureError,
    WindowNotFoundError,
    capture_window,
    capture_window_image,
    compute_shadow_crop_box,
    list_windows,
)


def _solid_bgra(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    r, g, b = rgb
    return bytes([b, g, r, 255]) * (width * height)


def _gradient_bgra(width: int, height: int) -> bytes:
    buf = bytearray(width * height * 4)
    idx = 0
    for y in range(height):
        for x in range(width):
            buf[idx] = (x * 7) % 256
            buf[idx + 1] = (y * 11) % 256
            buf[idx + 2] = ((x + y) * 5) % 256
            buf[idx + 3] = 255
            idx += 4
    return bytes(buf)


@dataclass
class FakeWindowRecord:
    hwnd: int
    class_name: str
    title: str
    pid: int
    process_name: str
    rect: Rect
    extended_bounds: Rect | None
    visible: bool = True
    iconic: bool = False
    cloaked: bool = False
    children: list[int] = field(default_factory=list)


class FakeWin32Backend:
    """In-memory Win32Backend double tracking GDI allocations and posted messages."""

    def __init__(self, windows: list[FakeWindowRecord] | None = None) -> None:
        self.windows: dict[int, FakeWindowRecord] = {w.hwnd: w for w in (windows or [])}
        self.processes: list[ProcessInfo] = []
        self.posted_messages: list[tuple[int, int, int, int]] = []
        self.show_window_calls: list[tuple[int, int]] = []
        self.print_window_flags: list[int] = []
        self.fail_print_window: bool = False
        self.fail_get_dibits: bool = False
        self.blank_frame: bool = False
        self.released_dcs: list[tuple[int, int]] = []
        self.deleted_dcs: list[int] = []
        self.deleted_objects: list[int] = []
        self.selected_objects: list[tuple[int, int]] = []
        self.pane_texts: list[str] = []
        self._next_handle = 100

    def ensure_dpi_aware(self) -> None:
        return None

    def enum_windows(self) -> list[int]:
        return list(self.windows.keys())

    def enum_child_windows(self, hwnd: int) -> list[int]:
        win = self.windows.get(hwnd)
        return list(win.children) if win else []

    def is_window(self, hwnd: int) -> bool:
        return hwnd in self.windows

    def is_window_visible(self, hwnd: int) -> bool:
        return self.windows[hwnd].visible

    def is_iconic(self, hwnd: int) -> bool:
        return self.windows[hwnd].iconic

    def show_window(self, hwnd: int, cmd_show: int) -> bool:
        self.show_window_calls.append((hwnd, cmd_show))
        if cmd_show == SW_RESTORE and hwnd in self.windows:
            self.windows[hwnd].iconic = False
            return True
        return False

    def get_class_name(self, hwnd: int) -> str:
        if hwnd in self.windows:
            return self.windows[hwnd].class_name
        return "Windows.UI.Input.InputSite.WindowClass"

    def get_window_text(self, hwnd: int) -> str:
        return self.windows[hwnd].title

    def get_window_pid(self, hwnd: int) -> int:
        return self.windows[hwnd].pid

    def get_process_name(self, pid: int) -> str:
        for w in self.windows.values():
            if w.pid == pid:
                return w.process_name
        return ""

    def get_window_rect(self, hwnd: int) -> Rect:
        return self.windows[hwnd].rect

    def get_extended_frame_bounds(self, hwnd: int) -> Rect | None:
        return self.windows[hwnd].extended_bounds

    def is_window_cloaked(self, hwnd: int) -> bool:
        return self.windows[hwnd].cloaked

    def post_message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> bool:
        self.posted_messages.append((hwnd, msg, wparam, lparam))
        return True

    def get_dc(self, hwnd: int) -> int:
        self._next_handle += 1
        return self._next_handle

    def release_dc(self, hwnd: int, hdc: int) -> int:
        self.released_dcs.append((hwnd, hdc))
        return 1

    def create_compatible_dc(self, hdc: int) -> int:
        self._next_handle += 1
        return self._next_handle

    def delete_dc(self, hdc: int) -> bool:
        self.deleted_dcs.append(hdc)
        return True

    def create_compatible_bitmap(self, hdc: int, width: int, height: int) -> int:
        self._next_handle += 1
        return self._next_handle

    def select_object(self, hdc: int, obj: int) -> int:
        self.selected_objects.append((hdc, obj))
        return 999

    def delete_object(self, obj: int) -> bool:
        self.deleted_objects.append(obj)
        return True

    def print_window(self, hwnd: int, mem_dc: int, flags: int) -> bool:
        self.print_window_flags.append(flags)
        return not self.fail_print_window

    def get_dibits_bgra(self, mem_dc: int, bitmap: int, width: int, height: int) -> bytes:
        if self.fail_get_dibits:
            raise CaptureError("Simulated GetDIBits failure")
        if self.blank_frame:
            return _solid_bgra(width, height, (0, 0, 0))
        return _gradient_bgra(width, height)

    def list_processes(self) -> list[ProcessInfo]:
        return list(self.processes)

    def read_terminal_panes_text(self, hwnd: int, max_chars: int = 8000) -> list[str]:
        return [text[:max_chars] for text in self.pane_texts]


def test_compute_shadow_crop_box_standard_win11_inset() -> None:
    win_rect = Rect(100, 50, 920, 660)  # 820x610
    ext_rect = Rect(108, 50, 912, 652)  # 8px left/right/bottom shadow
    assert compute_shadow_crop_box(win_rect, ext_rect) == (8, 0, 812, 602)


def test_compute_shadow_crop_box_clamps_and_handles_degenerate() -> None:
    win_rect = Rect(0, 0, 100, 100)
    assert compute_shadow_crop_box(win_rect, None) is None
    # Extended slightly outside GetWindowRect clamps to 0..100
    assert compute_shadow_crop_box(win_rect, Rect(-5, -5, 110, 110)) == (0, 0, 100, 100)
    # Non-overlapping rect returns None
    assert compute_shadow_crop_box(win_rect, Rect(200, 200, 300, 300)) is None
    # Zero-sized window returns None
    assert compute_shadow_crop_box(Rect(0, 0, 0, 100), Rect(0, 0, 50, 50)) is None


def test_list_windows_filters_visible_cloaked_class_and_title() -> None:
    backend = FakeWin32Backend(
        [
            FakeWindowRecord(
                hwnd=1,
                class_name="CASCADIA_HOSTING_WINDOW_CLASS",
                title="Windows PowerShell",
                pid=101,
                process_name="WindowsTerminal.exe",
                rect=Rect(0, 0, 820, 520),
                extended_bounds=Rect(8, 0, 812, 512),
            ),
            FakeWindowRecord(
                hwnd=2,
                class_name="Notepad",
                title="notes.txt - Notepad",
                pid=102,
                process_name="notepad.exe",
                rect=Rect(10, 10, 510, 410),
                extended_bounds=Rect(10, 10, 510, 410),
            ),
            FakeWindowRecord(
                hwnd=3,
                class_name="ApplicationFrameWindow",
                title="Settings",
                pid=103,
                process_name="ApplicationFrameHost.exe",
                rect=Rect(0, 0, 600, 400),
                extended_bounds=None,
                cloaked=True,
            ),
            FakeWindowRecord(
                hwnd=4,
                class_name="HiddenClass",
                title="Hidden",
                pid=104,
                process_name="bg.exe",
                rect=Rect(0, 0, 200, 200),
                extended_bounds=None,
                visible=False,
            ),
        ]
    )

    visible = list_windows(backend=backend)
    assert [w.hwnd for w in visible] == [2, 1]

    wt_only = list_windows(filter_class="cascadia", backend=backend)
    assert [w.hwnd for w in wt_only] == [1]

    title_only = list_windows(filter_title="notes", backend=backend)
    assert [w.hwnd for w in title_only] == [2]

    all_wins = list_windows(visible_only=False, include_cloaked=True, backend=backend)
    assert {w.hwnd for w in all_wins} == {1, 2, 3, 4}


def test_capture_window_crops_shadow_and_saves_png(tmp_path: Path) -> None:
    backend = FakeWin32Backend(
        [
            FakeWindowRecord(
                hwnd=42,
                class_name="CASCADIA_HOSTING_WINDOW_CLASS",
                title="PowerShell",
                pid=500,
                process_name="WindowsTerminal.exe",
                rect=Rect(10, 20, 130, 100),  # 120x80
                extended_bounds=Rect(18, 20, 122, 92),  # 104x72 after shadow crop
            )
        ]
    )
    out = tmp_path / "shot.png"
    res = capture_window(
        title_pattern="powershell",
        output_path=out,
        crop_shadow=True,
        include_base64=True,
        backend=backend,
    )

    assert Path(res.output_path).exists()
    assert (res.width, res.height) == (104, 72)
    assert res.uncropped_size == (120, 80)
    assert res.crop_box == (8, 0, 112, 72)
    assert res.cropped_shadow is True
    assert res.warnings == []
    assert res.base64_data is not None
    assert base64.b64decode(res.base64_data)[:8] == b"\x89PNG\r\n\x1a\n"
    with Image.open(res.output_path) as im:
        assert im.size == (104, 72)


def test_capture_window_minimized_auto_restore_and_refuse() -> None:
    backend = FakeWin32Backend(
        [
            FakeWindowRecord(
                hwnd=77,
                class_name="Notepad",
                title="MinDoc",
                pid=200,
                process_name="notepad.exe",
                rect=Rect(0, 0, 300, 200),
                extended_bounds=Rect(0, 0, 300, 200),
                iconic=True,
            )
        ]
    )

    with pytest.raises(CaptureError, match="IsIconic=True"):
        capture_window_image(77, restore_minimized=False, backend=backend)

    img, _, warnings, _, _ = capture_window_image(77, restore_minimized=True, backend=backend)
    assert img.size == (300, 200)
    assert (77, SW_RESTORE) in backend.show_window_calls
    assert any("minimized" in w.lower() for w in warnings)


def test_capture_window_cleans_up_gdi_handles_on_failure_and_warns_blank() -> None:
    backend = FakeWin32Backend(
        [
            FakeWindowRecord(
                hwnd=99,
                class_name="Chrome_WidgetWin_1",
                title="Browser",
                pid=300,
                process_name="chrome.exe",
                rect=Rect(0, 0, 80, 60),
                extended_bounds=None,
            )
        ]
    )
    backend.fail_get_dibits = True
    with pytest.raises(CaptureError, match="GetDIBits"):
        capture_window_image(99, backend=backend)

    assert len(backend.deleted_objects) == 1
    assert len(backend.deleted_dcs) == 1
    assert len(backend.released_dcs) == 1

    backend.fail_get_dibits = False
    backend.blank_frame = True
    _, _, warnings, _, _ = capture_window_image(99, backend=backend)
    assert any("blank" in w.lower() for w in warnings)


def test_capture_window_not_found_raises() -> None:
    backend = FakeWin32Backend([])
    with pytest.raises(WindowNotFoundError):
        capture_window(process_name="doesnotexist", backend=backend)
