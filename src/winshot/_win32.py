"""Pure-ctypes Win32 bindings with explicit 64-bit types and non-Windows import guards."""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

# Win32 constants
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14

PW_RENDERFULLCONTENT = 0x00000002
PW_DEFAULT = 0x00000000

WM_CLOSE = 0x0010
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102

SW_RESTORE = 9
SW_SHOWNOACTIVATE = 4

DIB_RGB_COLORS = 0
BI_RGB = 0

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
MAX_PATH = 260


class Win32Error(RuntimeError):
    """Base exception for Win32 API and capture/automation errors."""


class PlatformNotSupportedError(Win32Error):
    """Raised when Win32 runtime APIs are invoked on a non-Windows platform."""


@dataclass(frozen=True, slots=True)
class Rect:
    """Screen-space rectangle in physical pixels."""

    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    def to_dict(self) -> dict[str, int]:
        return {
            "left": self.left,
            "top": self.top,
            "right": self.right,
            "bottom": self.bottom,
            "width": self.width,
            "height": self.height,
        }


@dataclass(frozen=True, slots=True)
class ProcessInfo:
    """Snapshot entry for a running Windows process."""

    pid: int
    parent_pid: int
    exe_name: str


class Win32Backend(Protocol):
    """Abstraction over Win32 APIs so capture and terminal modules are unit-testable."""

    def ensure_dpi_aware(self) -> None: ...
    def enum_windows(self) -> list[int]: ...
    def enum_child_windows(self, hwnd: int) -> list[int]: ...
    def is_window(self, hwnd: int) -> bool: ...
    def is_window_visible(self, hwnd: int) -> bool: ...
    def is_iconic(self, hwnd: int) -> bool: ...
    def show_window(self, hwnd: int, cmd_show: int) -> bool: ...
    def get_class_name(self, hwnd: int) -> str: ...
    def get_window_text(self, hwnd: int) -> str: ...
    def get_window_pid(self, hwnd: int) -> int: ...
    def get_process_name(self, pid: int) -> str: ...
    def get_window_rect(self, hwnd: int) -> Rect: ...
    def get_extended_frame_bounds(self, hwnd: int) -> Rect | None: ...
    def is_window_cloaked(self, hwnd: int) -> bool: ...
    def post_message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> bool: ...
    def get_dc(self, hwnd: int) -> int: ...
    def release_dc(self, hwnd: int, hdc: int) -> int: ...
    def create_compatible_dc(self, hdc: int) -> int: ...
    def delete_dc(self, hdc: int) -> bool: ...
    def create_compatible_bitmap(self, hdc: int, width: int, height: int) -> int: ...
    def select_object(self, hdc: int, obj: int) -> int: ...
    def delete_object(self, obj: int) -> bool: ...
    def print_window(self, hwnd: int, mem_dc: int, flags: int) -> bool: ...
    def get_dibits_bgra(self, mem_dc: int, bitmap: int, width: int, height: int) -> bytes: ...
    def list_processes(self) -> list[ProcessInfo]: ...


if sys.platform == "win32":
    import ctypes.wintypes as wintypes

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * MAX_PATH),
        ]

    _ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class CtypesWin32Backend:
    """Live Win32 backend implemented via pure ctypes."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise PlatformNotSupportedError(
                f"winshot requires Windows (current platform: {sys.platform!r})."
            )
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self._dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        try:
            self._shcore: Any = ctypes.WinDLL("shcore", use_last_error=True)
        except OSError:
            self._shcore = None

        self._configure_signatures()
        self._dpi_initialized = False

    def _configure_signatures(self) -> None:
        u = self._user32
        g = self._gdi32
        d = self._dwmapi
        k = self._kernel32

        u.EnumWindows.argtypes = [_ENUM_PROC, wintypes.LPARAM]
        u.EnumWindows.restype = wintypes.BOOL

        u.EnumChildWindows.argtypes = [wintypes.HWND, _ENUM_PROC, wintypes.LPARAM]
        u.EnumChildWindows.restype = wintypes.BOOL

        u.IsWindow.argtypes = [wintypes.HWND]
        u.IsWindow.restype = wintypes.BOOL

        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsWindowVisible.restype = wintypes.BOOL

        u.IsIconic.argtypes = [wintypes.HWND]
        u.IsIconic.restype = wintypes.BOOL

        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.ShowWindow.restype = wintypes.BOOL

        u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetClassNameW.restype = ctypes.c_int

        u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u.GetWindowTextLengthW.restype = ctypes.c_int

        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetWindowTextW.restype = ctypes.c_int

        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD

        u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.GetWindowRect.restype = wintypes.BOOL

        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.PostMessageW.restype = wintypes.BOOL

        u.GetDC.argtypes = [wintypes.HWND]
        u.GetDC.restype = wintypes.HDC

        u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u.ReleaseDC.restype = ctypes.c_int

        u.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        u.PrintWindow.restype = wintypes.BOOL

        g.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g.CreateCompatibleDC.restype = wintypes.HDC

        g.DeleteDC.argtypes = [wintypes.HDC]
        g.DeleteDC.restype = wintypes.BOOL

        g.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        g.CreateCompatibleBitmap.restype = wintypes.HBITMAP

        g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g.SelectObject.restype = wintypes.HGDIOBJ

        g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g.DeleteObject.restype = wintypes.BOOL

        g.GetDIBits.argtypes = [
            wintypes.HDC,
            wintypes.HBITMAP,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.c_void_p,
            ctypes.POINTER(BITMAPINFOHEADER),
            wintypes.UINT,
        ]
        g.GetDIBits.restype = ctypes.c_int

        d.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        d.DwmGetWindowAttribute.restype = ctypes.HRESULT

        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE

        k.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k.QueryFullProcessImageNameW.restype = wintypes.BOOL

        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL

        k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE

        k.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k.Process32FirstW.restype = wintypes.BOOL

        k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k.Process32NextW.restype = wintypes.BOOL

    def ensure_dpi_aware(self) -> None:
        """Enable Per-Monitor v2 DPI awareness (fallback to shcore(2) / user32)."""
        if self._dpi_initialized:
            return
        self._dpi_initialized = True

        # Try shcore.SetProcessDpiAwareness(PROCESS_PER_MONITOR_DPI_AWARE = 2) first,
        # matching the proven prototype, and also SetProcessDpiAwarenessContext(-4) if available.
        if self._shcore is not None:
            try:
                self._shcore.SetProcessDpiAwareness(2)
                return
            except Exception:
                pass
        try:
            self._user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            return
        except Exception:
            pass
        try:
            self._user32.SetProcessDPIAware()
        except Exception:
            pass

    def enum_windows(self) -> list[int]:
        hwnds: list[int] = []

        def _cb(hwnd: int, _lparam: int) -> bool:
            hwnds.append(int(hwnd))
            return True

        self._user32.EnumWindows(_ENUM_PROC(_cb), 0)
        return hwnds

    def enum_child_windows(self, hwnd: int) -> list[int]:
        children: list[int] = []

        def _cb(child: int, _lparam: int) -> bool:
            children.append(int(child))
            return True

        self._user32.EnumChildWindows(wintypes.HWND(hwnd), _ENUM_PROC(_cb), 0)
        return children

    def is_window(self, hwnd: int) -> bool:
        return bool(self._user32.IsWindow(wintypes.HWND(hwnd)))

    def is_window_visible(self, hwnd: int) -> bool:
        return bool(self._user32.IsWindowVisible(wintypes.HWND(hwnd)))

    def is_iconic(self, hwnd: int) -> bool:
        return bool(self._user32.IsIconic(wintypes.HWND(hwnd)))

    def show_window(self, hwnd: int, cmd_show: int) -> bool:
        return bool(self._user32.ShowWindow(wintypes.HWND(hwnd), cmd_show))

    def get_class_name(self, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(256)
        length = self._user32.GetClassNameW(wintypes.HWND(hwnd), buf, 256)
        return buf.value if length > 0 else ""

    def get_window_text(self, hwnd: int) -> str:
        length = self._user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        self._user32.GetWindowTextW(wintypes.HWND(hwnd), buf, length + 1)
        return buf.value

    def get_window_pid(self, hwnd: int) -> int:
        pid = wintypes.DWORD(0)
        self._user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        return int(pid.value)

    def get_process_name(self, pid: int) -> str:
        if pid <= 0:
            return ""
        handle = self._kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if self._kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return Path(buf.value).name
            return ""
        finally:
            self._kernel32.CloseHandle(handle)

    def get_window_rect(self, hwnd: int) -> Rect:
        rect = wintypes.RECT()
        ok = self._user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
        if not ok:
            err = ctypes.get_last_error()
            raise Win32Error(f"GetWindowRect failed for HWND {hwnd} (WinError {err}).")
        return Rect(int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))

    def get_extended_frame_bounds(self, hwnd: int) -> Rect | None:
        rect = wintypes.RECT()
        hr = self._dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if hr != 0:
            return None
        return Rect(int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))

    def is_window_cloaked(self, hwnd: int) -> bool:
        cloaked = wintypes.DWORD(0)
        hr = self._dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(DWMWA_CLOAKED),
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return hr == 0 and cloaked.value != 0

    def post_message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> bool:
        return bool(
            self._user32.PostMessageW(
                wintypes.HWND(hwnd),
                wintypes.UINT(msg),
                wintypes.WPARAM(wparam),
                wintypes.LPARAM(lparam),
            )
        )

    def get_dc(self, hwnd: int) -> int:
        return int(self._user32.GetDC(wintypes.HWND(hwnd)) or 0)

    def release_dc(self, hwnd: int, hdc: int) -> int:
        return int(self._user32.ReleaseDC(wintypes.HWND(hwnd), wintypes.HDC(hdc)))

    def create_compatible_dc(self, hdc: int) -> int:
        return int(self._gdi32.CreateCompatibleDC(wintypes.HDC(hdc)) or 0)

    def delete_dc(self, hdc: int) -> bool:
        return bool(self._gdi32.DeleteDC(wintypes.HDC(hdc)))

    def create_compatible_bitmap(self, hdc: int, width: int, height: int) -> int:
        return int(self._gdi32.CreateCompatibleBitmap(wintypes.HDC(hdc), width, height) or 0)

    def select_object(self, hdc: int, obj: int) -> int:
        return int(self._gdi32.SelectObject(wintypes.HDC(hdc), wintypes.HGDIOBJ(obj)) or 0)

    def delete_object(self, obj: int) -> bool:
        return bool(self._gdi32.DeleteObject(wintypes.HGDIOBJ(obj)))

    def print_window(self, hwnd: int, mem_dc: int, flags: int) -> bool:
        return bool(
            self._user32.PrintWindow(
                wintypes.HWND(hwnd), wintypes.HDC(mem_dc), wintypes.UINT(flags)
            )
        )

    def get_dibits_bgra(self, mem_dc: int, bitmap: int, width: int, height: int) -> bytes:
        bi = BITMAPINFOHEADER()
        bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.biWidth = width
        bi.biHeight = -height  # Top-down DIB
        bi.biPlanes = 1
        bi.biBitCount = 32
        bi.biCompression = BI_RGB
        buf = ctypes.create_string_buffer(width * height * 4)
        lines = self._gdi32.GetDIBits(
            wintypes.HDC(mem_dc),
            wintypes.HBITMAP(bitmap),
            0,
            height,
            buf,
            ctypes.byref(bi),
            DIB_RGB_COLORS,
        )
        if lines == 0:
            err = ctypes.get_last_error()
            raise Win32Error(f"GetDIBits failed (WinError {err}).")
        return buf.raw

    def list_processes(self) -> list[ProcessInfo]:
        snap = self._kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == INVALID_HANDLE_VALUE:
            return []
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            processes: list[ProcessInfo] = []
            if self._kernel32.Process32FirstW(snap, ctypes.byref(entry)):
                while True:
                    processes.append(
                        ProcessInfo(
                            pid=int(entry.th32ProcessID),
                            parent_pid=int(entry.th32ParentProcessID),
                            exe_name=str(entry.szExeFile),
                        )
                    )
                    if not self._kernel32.Process32NextW(snap, ctypes.byref(entry)):
                        break
            return processes
        finally:
            self._kernel32.CloseHandle(snap)


_DEFAULT_BACKEND: CtypesWin32Backend | None = None


def get_default_backend() -> CtypesWin32Backend:
    """Return a lazily constructed singleton CtypesWin32Backend on Windows."""
    global _DEFAULT_BACKEND
    if _DEFAULT_BACKEND is None:
        _DEFAULT_BACKEND = CtypesWin32Backend()
    return _DEFAULT_BACKEND
