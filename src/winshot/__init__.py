"""winshot: AI-ready Windows 11 terminal lab automation and screenshot library, CLI, and MCP."""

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
    TerminalCaptureResult,
    TerminalCloseResult,
    TerminalError,
    TerminalRunResult,
    TerminalSendResult,
    TerminalSession,
    TerminalSessionOpenResult,
    capture_terminal_session,
    close_all_terminal_sessions,
    close_terminal_session,
    encode_powershell_command,
    open_terminal_session,
    run_in_terminal_and_capture,
    send_terminal_input,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "CaptureError",
    "CaptureResult",
    "PlatformNotSupportedError",
    "Rect",
    "SplitPaneConfig",
    "TerminalCaptureResult",
    "TerminalCloseResult",
    "TerminalError",
    "TerminalRunResult",
    "TerminalSendResult",
    "TerminalSession",
    "TerminalSessionOpenResult",
    "Win32Error",
    "WindowInfo",
    "WindowNotFoundError",
    "capture_terminal_session",
    "capture_window",
    "close_all_terminal_sessions",
    "close_terminal_session",
    "compute_shadow_crop_box",
    "encode_powershell_command",
    "list_windows",
    "open_terminal_session",
    "run_in_terminal_and_capture",
    "send_terminal_input",
]
