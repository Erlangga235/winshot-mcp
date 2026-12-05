"""winshot: Windows 11 offscreen window & Windows Terminal screenshot library, CLI, and MCP."""

from __future__ import annotations

from ._win32 import PlatformNotSupportedError, Rect, Win32Error
from .capture import (
    CaptureError,
    CaptureResult,
    WindowInfo,
    WindowNotFoundError,
    capture_window,
    compute_shadow_crop_box,
    list_windows,
)
from .terminal import (
    SplitPaneConfig,
    TerminalError,
    TerminalRunResult,
    encode_powershell_command,
    run_in_terminal_and_capture,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "CaptureError",
    "CaptureResult",
    "PlatformNotSupportedError",
    "Rect",
    "SplitPaneConfig",
    "TerminalError",
    "TerminalRunResult",
    "Win32Error",
    "WindowInfo",
    "WindowNotFoundError",
    "capture_window",
    "compute_shadow_crop_box",
    "encode_powershell_command",
    "list_windows",
    "run_in_terminal_and_capture",
]
