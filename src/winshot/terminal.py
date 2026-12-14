"""Isolated Windows Terminal (wt.exe) automation, UTF-16 input, and deterministic waiting."""

from __future__ import annotations

import atexit
import base64
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Sequence

from PIL import Image, ImageChops

from ._win32 import (
    WM_CHAR,
    WM_CLOSE,
    WM_KEYDOWN,
    WM_KEYUP,
    Win32Backend,
    Win32Error,
    get_default_backend,
)
from .capture import (
    CaptureResult,
    WindowInfo,
    capture_window_image,
    encode_image_base64,
    is_blank_image,
    resolve_output_path,
)

WT_WINDOW_CLASS = "CASCADIA_HOSTING_WINDOW_CLASS"
WT_INPUT_SITE_CLASS = "Windows.UI.Input.InputSite.WindowClass"
DEFAULT_SESSION_TTL_SECONDS = 600.0
_CHAR_KEY_MAP: dict[str, int] = {
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "backspace": 0x08,
    "bs": 0x08,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
}
_VK_KEY_MAP: dict[str, int] = {
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "delete": 0x2E,
    "del": 0x2E,
    "page_up": 0x21,
    "pgup": 0x21,
    "page_down": 0x22,
    "pgdn": 0x22,
}
SHELL_EXE_NAMES = frozenset(
    {
        "powershell.exe",
        "pwsh.exe",
        "cmd.exe",
        "wsl.exe",
        "bash.exe",
        "ubuntu.exe",
        "debian.exe",
        "kali.exe",
    }
)
TERMINAL_HOST_EXES = frozenset({"windowsterminal.exe", "openconsole.exe", "conhost.exe"})
IGNORED_CHILD_EXES = frozenset({"conhost.exe", "openconsole.exe", "wslhost.exe", "wslrelay.exe"})


class TerminalError(Win32Error):
    """Raised when spawning, driving, or closing an isolated Windows Terminal fails."""


@dataclass(frozen=True, slots=True)
class SplitPaneConfig:
    """Configuration for splitting the spawned Windows Terminal into a second pane."""

    direction: Literal["horizontal", "vertical"] = "horizontal"
    profile: str | None = None
    commands: str | list[str] = field(default_factory=list)
    ratio: float = 0.5
    workdir: str | None = None

    def __post_init__(self) -> None:
        if self.direction not in ("horizontal", "vertical"):
            raise ValueError(
                f"split_pane.direction must be 'horizontal' or 'vertical', got {self.direction!r}."
            )
        if not (0.05 <= self.ratio <= 0.95):
            raise ValueError(f"split_pane.ratio must be between 0.05 and 0.95, got {self.ratio}.")


def _attach_text_fields(
    payload: dict[str, Any],
    panes_text: dict[str, str] | None,
    *,
    preferred_pane: str = "primary",
) -> None:
    if panes_text is None:
        return
    payload["panes"] = dict(panes_text)
    if preferred_pane in panes_text:
        payload["text"] = panes_text[preferred_pane]
    elif panes_text:
        payload["text"] = next(iter(panes_text.values()))
    else:
        payload["text"] = ""


@dataclass(slots=True)
class TerminalRunResult:
    """Combined result of running commands in an isolated Windows Terminal and capturing it."""

    capture: CaptureResult
    window_id: str
    profile: str
    commands: list[str]
    split_pane_used: bool
    settled: bool
    elapsed_seconds: float
    panes_text: dict[str, str] | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self, include_base64: bool = False) -> dict[str, Any]:
        data = self.capture.to_dict(include_base64=include_base64)
        data["terminal"] = {
            "window_id": self.window_id,
            "profile": self.profile,
            "commands": list(self.commands),
            "split_pane_used": self.split_pane_used,
            "settled": self.settled,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
        }
        _attach_text_fields(data, self.panes_text)
        if self.warnings:
            existing = data.get("warnings", [])
            data["warnings"] = list(dict.fromkeys([*existing, *self.warnings]))
        return data


@dataclass(slots=True)
class TerminalSession:
    """Tracked state for an isolated Windows Terminal session spawned by winshot."""

    session_id: str
    hwnd: int
    profile: str
    workdir: str | None
    has_split_pane: bool
    split_direction: Literal["horizontal", "vertical"] | None
    split_profile: str | None
    active_pane: Literal["primary", "split"]
    primary_shell_pids: set[int]
    split_shell_pids: set[int]
    tracked_shell_pids: set[int]
    created_at: float
    last_used_at: float
    idle_ttl_seconds: float
    wt_executable: str

    def metadata(self, *, active_processes: bool) -> dict[str, Any]:
        """Return JSON-serializable session metadata."""
        return {
            "session_id": self.session_id,
            "hwnd": self.hwnd,
            "profile": self.profile,
            "workdir": self.workdir,
            "has_split_pane": self.has_split_pane,
            "split_direction": self.split_direction,
            "split_profile": self.split_profile,
            "active_pane": self.active_pane,
            "active_processes": active_processes,
            "idle_ttl_seconds": self.idle_ttl_seconds,
        }


@dataclass(slots=True)
class TerminalSessionOpenResult:
    """Result returned when opening an isolated Windows Terminal session."""

    session: TerminalSession
    settled: bool
    active_processes: bool
    elapsed_seconds: float
    capture: CaptureResult | None = None
    panes_text: dict[str, str] | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self, include_base64: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = (
            self.capture.to_dict(include_base64=include_base64) if self.capture is not None else {}
        )
        data["session"] = self.session.metadata(active_processes=self.active_processes)
        data["settled"] = self.settled
        data["elapsed_seconds"] = round(self.elapsed_seconds, 3)
        _attach_text_fields(data, self.panes_text, preferred_pane=self.session.active_pane)
        merged_warnings = list(dict.fromkeys([*(data.get("warnings", [])), *self.warnings]))
        if merged_warnings:
            data["warnings"] = merged_warnings
        return data


@dataclass(slots=True)
class TerminalSendResult:
    """Result returned after sending text/keys to a managed Windows Terminal session."""

    session: TerminalSession
    pane: Literal["primary", "split"]
    wait_mode: Literal["visual", "idle", "none"]
    settled: bool
    active_processes: bool
    elapsed_seconds: float
    capture: CaptureResult | None = None
    panes_text: dict[str, str] | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self, include_base64: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = (
            self.capture.to_dict(include_base64=include_base64) if self.capture is not None else {}
        )
        data["session"] = self.session.metadata(active_processes=self.active_processes)
        data["pane"] = self.pane
        data["wait_mode"] = self.wait_mode
        data["settled"] = self.settled
        data["elapsed_seconds"] = round(self.elapsed_seconds, 3)
        _attach_text_fields(data, self.panes_text, preferred_pane=self.pane)
        merged_warnings = list(dict.fromkeys([*(data.get("warnings", [])), *self.warnings]))
        if merged_warnings:
            data["warnings"] = merged_warnings
        return data


@dataclass(slots=True)
class TerminalCaptureResult:
    """Result returned when capturing a managed Windows Terminal session."""

    session: TerminalSession
    capture: CaptureResult
    settled: bool
    active_processes: bool
    elapsed_seconds: float
    panes_text: dict[str, str] | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self, include_base64: bool = False) -> dict[str, Any]:
        data = self.capture.to_dict(include_base64=include_base64)
        data["session"] = self.session.metadata(active_processes=self.active_processes)
        data["settled"] = self.settled
        data["elapsed_seconds"] = round(self.elapsed_seconds, 3)
        _attach_text_fields(data, self.panes_text, preferred_pane=self.session.active_pane)
        merged_warnings = list(dict.fromkeys([*(data.get("warnings", [])), *self.warnings]))
        if merged_warnings:
            data["warnings"] = merged_warnings
        return data


@dataclass(slots=True)
class TerminalReadResult:
    """Result returned when reading text buffers from a managed Windows Terminal session."""

    session: TerminalSession
    pane: Literal["primary", "split", "all"]
    panes_text: dict[str, str]
    active_processes: bool
    elapsed_seconds: float

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "session": self.session.metadata(active_processes=self.active_processes),
            "pane": self.pane,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
        }
        preferred = self.session.active_pane if self.pane == "all" else self.pane
        _attach_text_fields(data, self.panes_text, preferred_pane=preferred)
        return data


@dataclass(slots=True)
class TerminalCloseResult:
    """Result returned after closing a managed Windows Terminal session."""

    session_id: str
    hwnd: int
    closed: bool
    capture: CaptureResult | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self, include_base64: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = (
            self.capture.to_dict(include_base64=include_base64) if self.capture is not None else {}
        )
        data["session_id"] = self.session_id
        data["hwnd"] = self.hwnd
        data["closed"] = self.closed
        merged_warnings = list(dict.fromkeys([*(data.get("warnings", [])), *self.warnings]))
        if merged_warnings:
            data["warnings"] = merged_warnings
        return data


def encode_powershell_command(script: str) -> str:
    """Encode a PowerShell script as UTF-16LE base64 for ``powershell.exe -EncodedCommand``."""
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def is_powershell_profile(profile: str) -> bool:
    """Return True if the profile name targets Windows PowerShell or PowerShell 7+."""
    low = profile.lower()
    return "powershell" in low or "pwsh" in low


def _powershell_executable(profile: str) -> str:
    low = profile.lower()
    if "pwsh" in low or "core" in low or "7" in low:
        return "pwsh.exe"
    return "powershell.exe"


def _normalize_commands(commands: str | Sequence[str]) -> list[str]:
    if isinstance(commands, str):
        raw_lines = commands.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if len(raw_lines) > 1 and raw_lines[-1] == "":
            raw_lines = raw_lines[:-1]
        return [line for line in raw_lines if line != ""]
    normalized: list[str] = []
    for item in commands:
        text = str(item).replace("\r\n", "\n").replace("\r", "\n")
        lines = text.split("\n")
        if len(lines) > 1 and lines[-1] == "":
            lines = lines[:-1]
        normalized.extend(lines)
    return normalized


def _format_env_prepend_arg(env_prepend_path: str | Sequence[str] | None) -> str | None:
    if env_prepend_path is None:
        return None
    if isinstance(env_prepend_path, str):
        cleaned = env_prepend_path.strip()
        return cleaned or None
    parts = [str(p).strip() for p in env_prepend_path if str(p).strip()]
    return ";".join(parts) if parts else None


def build_wt_launch_args(
    window_id: str,
    *,
    profile: str = "Windows PowerShell",
    workdir: str | None = None,
    cols: int = 120,
    rows: int = 30,
    pos: str | None = None,
    env_prepend_path: str | Sequence[str] | None = None,
    wt_executable: str = "wt.exe",
) -> list[str]:
    """Build ``wt.exe`` CLI arguments for launching an isolated named terminal window."""
    args: list[str] = [wt_executable, "-w", window_id]
    if pos:
        args.extend(["--pos", pos])
    args.extend(["--size", f"{cols},{rows}", "-p", profile])
    if workdir:
        args.extend(["-d", workdir])

    prepend = _format_env_prepend_arg(env_prepend_path)
    if prepend and is_powershell_profile(profile):
        escaped = prepend.replace("'", "''")
        ps_script = f"$env:PATH = '{escaped};' + $env:PATH; Clear-Host"
        args.extend(
            [
                _powershell_executable(profile),
                "-NoLogo",
                "-NoExit",
                "-EncodedCommand",
                encode_powershell_command(ps_script),
            ]
        )
    elif is_powershell_profile(profile):
        args.extend(
            [
                _powershell_executable(profile),
                "-NoLogo",
                "-NoExit",
                "-EncodedCommand",
                encode_powershell_command("Clear-Host"),
            ]
        )
    return args


def build_wt_split_args(
    window_id: str,
    split: SplitPaneConfig,
    *,
    default_profile: str = "Windows PowerShell",
    default_workdir: str | None = None,
    wt_executable: str = "wt.exe",
) -> list[str]:
    """Build ``wt.exe -w <id> split-pane`` arguments for a secondary pane."""
    flag = "-H" if split.direction == "horizontal" else "-V"
    target_profile = split.profile or default_profile
    target_workdir = split.workdir if split.workdir is not None else default_workdir

    args: list[str] = [
        wt_executable,
        "-w",
        window_id,
        "split-pane",
        flag,
        "-s",
        f"{split.ratio:.2f}",
        "-p",
        target_profile,
    ]
    if target_workdir:
        args.extend(["-d", target_workdir])
    return args


def build_wt_move_focus_args(
    window_id: str,
    direction: Literal["up", "down", "left", "right", "first", "previous", "nextInOrder"],
    *,
    wt_executable: str = "wt.exe",
) -> list[str]:
    """Build ``wt.exe -w <id> move-focus <direction>`` arguments."""
    return [wt_executable, "-w", window_id, "move-focus", direction]


def _non_ps_path_prepend_command(profile: str, prepend: str) -> str:
    low = profile.lower()
    if "command prompt" in low or low == "cmd":
        return f'set "PATH={prepend};%PATH%" && cls'
    # POSIX / WSL shell: convert Windows drive path entries if needed via wslpath.
    entries = [p.strip() for p in prepend.split(";") if p.strip()]
    exprs: list[str] = []
    for entry in entries:
        if entry.startswith("/"):
            escaped = entry.replace('"', '\\"')
            exprs.append(f'"{escaped}"')
        else:
            escaped = entry.replace("'", "'\\''")
            exprs.append(f"$(wslpath -u '{escaped}')")
    joined = ":".join(exprs)
    return f'export PATH="{joined}:$PATH" && clear'


def get_wt_windows(backend: Win32Backend) -> set[int]:
    """Return HWNDs of all visible ``CASCADIA_HOSTING_WINDOW_CLASS`` windows."""
    hwnds: set[int] = set()
    for hwnd in backend.enum_windows():
        if backend.is_window_visible(hwnd) and backend.get_class_name(hwnd) == WT_WINDOW_CLASS:
            hwnds.add(int(hwnd))
    return hwnds


def find_input_site(hwnd: int, backend: Win32Backend) -> int:
    """Locate the XAML ``Windows.UI.Input.InputSite.WindowClass`` child HWND."""
    for child in backend.enum_child_windows(hwnd):
        if backend.get_class_name(child) == WT_INPUT_SITE_CLASS:
            return int(child)
    return int(hwnd)


def send_text_to_hwnd(
    target_hwnd: int,
    text: str,
    backend: Win32Backend,
    *,
    press_enter: bool = True,
    char_delay: float = 0.002,
) -> None:
    """Send text via UTF-16LE ``WM_CHAR`` messages (safe for non-BMP Unicode & multiline)."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if len(lines) > 1 and lines[-1] == "":
        lines = lines[:-1]

    for line in lines:
        utf16_bytes = line.encode("utf-16-le")
        prev_unit: int | None = None
        for idx in range(0, len(utf16_bytes), 2):
            code_unit = int.from_bytes(utf16_bytes[idx : idx + 2], "little")
            if char_delay > 0 and prev_unit == code_unit:
                # Extra spacing on repeated identical chars prevents XAML/PSReadLine double-reads.
                time.sleep(max(char_delay, 0.004))
            backend.post_message(target_hwnd, WM_CHAR, code_unit, 0)
            prev_unit = code_unit
            if char_delay > 0:
                time.sleep(char_delay)
        if press_enter:
            time.sleep(0.02)
            backend.post_message(target_hwnd, WM_CHAR, 0x0D, 0)


def read_terminal_panes(
    hwnd: int,
    backend: Win32Backend,
    *,
    max_chars: int = 8000,
    tail_lines: int | None = None,
) -> dict[str, str]:
    """Read text buffers from Windows Terminal panes via UIA and map by pane key."""
    raw_panes = backend.read_terminal_panes_text(hwnd, max_chars=max_chars)
    panes: dict[str, str] = {}
    for idx, text in enumerate(raw_panes):
        key = "primary" if idx == 0 else ("split" if idx == 1 else f"pane_{idx}")
        if tail_lines is not None and tail_lines > 0:
            lines = text.splitlines()
            text = "\n".join(lines[-tail_lines:])
        panes[key] = text
    return panes


def _resolve_named_key(key: str) -> tuple[int, int]:
    """Return ``(win32_msg, code)`` for a supported key name or ``ctrl+<a-z>`` combo."""
    norm = key.strip().lower().replace("-", "+")
    if norm in _CHAR_KEY_MAP:
        return WM_CHAR, _CHAR_KEY_MAP[norm]
    if norm in _VK_KEY_MAP:
        return WM_KEYDOWN, _VK_KEY_MAP[norm]
    if norm.startswith("ctrl+") and len(norm) == 6 and "a" <= norm[5] <= "z":
        return WM_CHAR, ord(norm[5]) - ord("a") + 1
    supported = sorted([*_CHAR_KEY_MAP, *_VK_KEY_MAP, "ctrl+<a-z>"])
    raise ValueError(f"Unsupported key {key!r}. Supported keys: {', '.join(supported)}.")


def send_keys_to_hwnd(
    target_hwnd: int,
    keys: Sequence[str],
    backend: Win32Backend,
    *,
    key_delay: float = 0.02,
) -> None:
    """Send named control/navigation keys via ``WM_CHAR`` or ``WM_KEYDOWN``/``WM_KEYUP``."""
    for key in keys:
        msg, code = _resolve_named_key(key)
        if msg == WM_CHAR:
            backend.post_message(target_hwnd, WM_CHAR, code, 0)
        else:
            backend.post_message(target_hwnd, WM_KEYDOWN, code, 0)
            backend.post_message(target_hwnd, WM_KEYUP, code, 0)
        if key_delay > 0:
            time.sleep(key_delay)


def compute_frame_diff_ratio(
    img_a: Image.Image,
    img_b: Image.Image,
    *,
    channel_threshold: int = 10,
) -> float:
    """Return fraction of pixels whose RGB values differ beyond ``channel_threshold``."""
    if img_a.size != img_b.size:
        return 1.0
    if img_a.width == 0 or img_a.height == 0:
        return 0.0
    diff = ImageChops.difference(img_a.convert("RGB"), img_b.convert("RGB"))
    # Max channel difference via grayscale conversion gives a fast C-level diff map.
    mask = diff.convert("L").point(lambda p: 255 if p > channel_threshold else 0)
    changed_pixels = mask.histogram()[255]
    return changed_pixels / float(img_a.width * img_a.height)


def snapshot_shell_pids(backend: Win32Backend) -> set[int]:
    """Return PIDs of currently running interactive shell executables."""
    return {
        proc.pid for proc in backend.list_processes() if proc.exe_name.lower() in SHELL_EXE_NAMES
    }


def _find_new_terminal_shell_pids(before_pids: set[int], backend: Win32Backend) -> set[int]:
    processes = backend.list_processes()
    by_pid = {p.pid: p for p in processes}
    found: set[int] = set()
    for proc in processes:
        if proc.pid in before_pids:
            continue
        if proc.exe_name.lower() not in SHELL_EXE_NAMES:
            continue
        parent = by_pid.get(proc.parent_pid)
        grandparent = by_pid.get(parent.parent_pid) if parent else None
        parent_name = parent.exe_name.lower() if parent else ""
        grand_name = grandparent.exe_name.lower() if grandparent else ""
        if parent_name in TERMINAL_HOST_EXES or grand_name in TERMINAL_HOST_EXES:
            found.add(proc.pid)
    return found


def has_active_descendant_processes(tracked_shell_pids: set[int], backend: Win32Backend) -> bool:
    """Return True if any tracked shell PID currently has a running non-console child process."""
    if not tracked_shell_pids:
        return False
    processes = backend.list_processes()
    exe_by_pid: dict[int, str] = {}
    children_by_parent: dict[int, list[tuple[int, str]]] = {}
    for proc in processes:
        low_exe = proc.exe_name.lower()
        exe_by_pid[proc.pid] = low_exe
        children_by_parent.setdefault(proc.parent_pid, []).append((proc.pid, low_exe))

    stack = list(tracked_shell_pids)
    visited = set(tracked_shell_pids)
    while stack:
        pid = stack.pop()
        parent_exe = exe_by_pid.get(pid, "")
        for child_pid, child_exe in children_by_parent.get(pid, ()):
            # WSL2 terminals launch wsl.exe -> wsl.exe -> wslhost.exe as session infrastructure.
            is_wsl_infra = parent_exe == "wsl.exe" and child_exe == "wsl.exe"
            if child_exe not in IGNORED_CHILD_EXES and not is_wsl_infra:
                return True
            if child_pid not in visited:
                visited.add(child_pid)
                stack.append(child_pid)
    return False


def _try_capture_frame(
    hwnd: int,
    backend: Win32Backend,
) -> (
    tuple[Image.Image, WindowInfo, list[str], tuple[int, int], tuple[int, int, int, int] | None]
    | None
):
    try:
        return capture_window_image(
            hwnd,
            crop_shadow=True,
            restore_minimized=False,
            backend=backend,
        )
    except Win32Error:
        return None


def wait_for_new_wt_window(
    before_hwnds: set[int],
    *,
    timeout_seconds: float,
    settle_ms: int,
    backend: Win32Backend,
) -> int:
    """Wait deterministically for a newly spawned Windows Terminal HWND and InputSite."""
    deadline = time.monotonic() + timeout_seconds
    new_hwnd: int | None = None

    while time.monotonic() < deadline:
        diff = sorted(get_wt_windows(backend) - before_hwnds)
        if diff:
            new_hwnd = diff[0]
            break
        time.sleep(0.05)

    if new_hwnd is None:
        raise TerminalError(
            f"Timed out after {timeout_seconds:.1f}s waiting for new Windows Terminal window."
        )

    # Wait for XAML InputSite child and initial non-blank paint.
    while time.monotonic() < deadline:
        has_input_site = any(
            backend.get_class_name(child) == WT_INPUT_SITE_CLASS
            for child in backend.enum_child_windows(new_hwnd)
        )
        if has_input_site:
            frame = _try_capture_frame(new_hwnd, backend)
            if frame is not None and not is_blank_image(frame[0]):
                break
        time.sleep(0.06)

    # Wait for initial shell prompt to finish rendering and stabilize.
    wait_until_settled(
        new_hwnd,
        tracked_shell_pids=set(),
        timeout_seconds=max(0.5, deadline - time.monotonic()),
        settle_ms=min(max(200, settle_ms), 600),
        backend=backend,
        require_change_first=False,
    )
    return new_hwnd


def wait_until_settled(
    hwnd: int,
    *,
    tracked_shell_pids: set[int],
    timeout_seconds: float,
    settle_ms: int,
    backend: Win32Backend,
    baseline_image: Image.Image | None = None,
    require_change_first: bool = False,
    poll_interval: float = 0.10,
    cursor_blink_tolerance: float = 0.002,
    ignore_active_processes: bool = False,
) -> tuple[
    tuple[Image.Image, WindowInfo, list[str], tuple[int, int], tuple[int, int, int, int] | None],
    bool,
]:
    """Poll child-process activity and PrintWindow frame stability until settled or timed out."""
    deadline = time.monotonic() + max(0.2, timeout_seconds)
    settle_secs = max(0.1, settle_ms / 1000.0)

    prev_img: Image.Image | None = baseline_image
    saw_change = not require_change_first
    stable_since: float | None = None
    last_frame: (
        tuple[Image.Image, WindowInfo, list[str], tuple[int, int], tuple[int, int, int, int] | None]
        | None
    ) = None

    while True:
        now = time.monotonic()
        busy = (
            False
            if ignore_active_processes
            else has_active_descendant_processes(tracked_shell_pids, backend)
        )
        frame = _try_capture_frame(hwnd, backend)

        if frame is not None:
            last_frame = frame
            curr_img = frame[0]
            if not is_blank_image(curr_img):
                if prev_img is not None:
                    diff_ratio = compute_frame_diff_ratio(prev_img, curr_img)
                    if diff_ratio > cursor_blink_tolerance:
                        saw_change = True
                        stable_since = None
                        prev_img = curr_img
                    elif not busy and saw_change:
                        if stable_since is None:
                            stable_since = now
                        elif (now - stable_since) >= settle_secs:
                            return frame, True
                    else:
                        stable_since = None
                else:
                    prev_img = curr_img
                    if not busy and saw_change:
                        stable_since = now
            else:
                stable_since = None
        else:
            stable_since = None

        if busy:
            stable_since = None

        if now >= deadline:
            if last_frame is None:
                last_frame = capture_window_image(
                    hwnd, crop_shadow=True, restore_minimized=False, backend=backend
                )
            return last_frame, False

        sleep_for = min(poll_interval, max(0.01, deadline - time.monotonic()))
        time.sleep(sleep_for)


def close_terminal_window(
    hwnd: int,
    backend: Win32Backend,
    *,
    timeout_seconds: float = 5.0,
) -> bool:
    """Close only the spawned Windows Terminal ``hwnd`` cleanly."""
    if not backend.is_window(hwnd):
        return True

    backend.post_message(hwnd, WM_CLOSE, 0, 0)
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if not backend.is_window(hwnd):
            return True
        time.sleep(0.1)

    # If a still-running command or modal confirm kept the window open, send Ctrl+C + exit.
    target = find_input_site(hwnd, backend)
    backend.post_message(target, WM_CHAR, 0x03, 0)
    time.sleep(0.05)
    send_text_to_hwnd(target, "exit", backend, press_enter=True, char_delay=0.0)
    backend.post_message(hwnd, WM_CLOSE, 0, 0)

    retry_deadline = time.monotonic() + 2.0
    while time.monotonic() < retry_deadline:
        if not backend.is_window(hwnd):
            return True
        time.sleep(0.1)
    return not backend.is_window(hwnd)


def _wait_for_new_pane_ready(
    hwnd: int,
    before_shell_pids: set[int],
    baseline_image: Image.Image | None,
    *,
    timeout_seconds: float,
    settle_ms: int,
    backend: Win32Backend,
) -> set[int]:
    """Wait for a split-pane shell to spawn and render its prompt before sending input."""
    deadline = time.monotonic() + timeout_seconds
    new_shells: set[int] = set()
    saw_visual_change = False

    while time.monotonic() < deadline:
        new_shells = _find_new_terminal_shell_pids(before_shell_pids, backend)
        frame = _try_capture_frame(hwnd, backend)
        if frame is not None and baseline_image is not None:
            if compute_frame_diff_ratio(baseline_image, frame[0]) > 0.002:
                saw_visual_change = True
        if new_shells and saw_visual_change:
            break
        time.sleep(0.08)

    wait_until_settled(
        hwnd,
        tracked_shell_pids=new_shells,
        timeout_seconds=max(0.5, deadline - time.monotonic()),
        settle_ms=min(max(250, settle_ms), 600),
        backend=backend,
        baseline_image=baseline_image,
        require_change_first=False,
    )
    return new_shells


def _run_commands_in_active_pane(
    hwnd: int,
    commands: list[str],
    tracked_shell_pids: set[int],
    *,
    timeout_seconds: float,
    settle_ms: int,
    backend: Win32Backend,
    ignore_active_processes: bool = False,
) -> tuple[
    tuple[Image.Image, WindowInfo, list[str], tuple[int, int], tuple[int, int, int, int] | None],
    bool,
]:
    if not commands:
        return wait_until_settled(
            hwnd,
            tracked_shell_pids=tracked_shell_pids,
            timeout_seconds=timeout_seconds,
            settle_ms=settle_ms,
            backend=backend,
            ignore_active_processes=ignore_active_processes,
        )

    target = find_input_site(hwnd, backend)
    baseline_frame = _try_capture_frame(hwnd, backend)
    baseline_img = baseline_frame[0] if baseline_frame else None
    last_frame = baseline_frame
    deadline = time.monotonic() + max(1.0, timeout_seconds)

    for cmd in commands:
        deadline_remaining = max(0.5, deadline - time.monotonic())
        send_text_to_hwnd(target, cmd, backend)
        # Allow ConPTY/shell a brief moment to spawn any child process before polling idle.
        time.sleep(0.12)
        frame, settled = wait_until_settled(
            hwnd,
            tracked_shell_pids=tracked_shell_pids,
            timeout_seconds=deadline_remaining,
            settle_ms=settle_ms,
            backend=backend,
            baseline_image=baseline_img,
            require_change_first=False,
            ignore_active_processes=ignore_active_processes,
        )
        baseline_img = frame[0]
        last_frame = frame
        if not settled:
            return frame, False

    assert last_frame is not None
    return last_frame, True


def _finalize_frame_capture(
    frame: tuple[
        Image.Image, WindowInfo, list[str], tuple[int, int], tuple[int, int, int, int] | None
    ],
    *,
    output_path: str | None,
    format: str,
    include_base64: bool,
    extra_warnings: Sequence[str] = (),
) -> CaptureResult:
    img, info, cap_warnings, uncropped_size, crop_box = frame
    resolved_path = resolve_output_path(output_path, format, prefix="winshot_wt")
    fmt_upper = "JPEG" if format.lower() in ("jpg", "jpeg") else format.upper()
    img.save(resolved_path, format=fmt_upper)
    b64 = encode_image_base64(img, format) if include_base64 else None
    return CaptureResult(
        output_path=str(resolved_path.resolve()),
        format="jpeg" if format.lower() == "jpg" else format.lower(),
        width=img.width,
        height=img.height,
        uncropped_size=uncropped_size,
        crop_box=crop_box,
        cropped_shadow=crop_box is not None,
        window=info,
        warnings=list(dict.fromkeys([*cap_warnings, *extra_warnings])),
        base64_data=b64,
    )


def _split_focus_direction(
    split_direction: Literal["horizontal", "vertical"] | None,
) -> Literal["down", "right"]:
    return "down" if split_direction == "horizontal" else "right"


def _focus_terminal_pane(
    window_id: str,
    pane: Literal["primary", "split"],
    *,
    split_direction: Literal["horizontal", "vertical"] | None,
    wt_executable: str,
    run_fn: Callable[..., Any],
) -> None:
    direction: Literal["first", "down", "right"] = (
        "first" if pane == "primary" else _split_focus_direction(split_direction)
    )
    args = build_wt_move_focus_args(window_id, direction, wt_executable=wt_executable)
    run_fn(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.10)


def _setup_split_and_run_initial(
    *,
    window_id: str,
    hwnd: int,
    profile: str,
    workdir: str | None,
    primary_cmds: list[str],
    split_cfg: SplitPaneConfig | None,
    primary_shells: set[int],
    overall_deadline: float,
    settle_ms: int,
    wt_path: str,
    backend: Win32Backend,
    run_fn: Callable[..., Any],
    ignore_active_processes: bool,
    focus_primary_if_idle: bool = False,
) -> tuple[
    tuple[Image.Image, WindowInfo, list[str], tuple[int, int], tuple[int, int, int, int] | None],
    bool,
    set[int],
    Literal["primary", "split"],
]:
    tracked_shells = set(primary_shells)
    split_shells: set[int] = set()
    active_pane: Literal["primary", "split"] = "primary"

    if split_cfg is not None:
        pre_split_shells = snapshot_shell_pids(backend)
        pre_split_frame = _try_capture_frame(hwnd, backend)
        pre_split_img = pre_split_frame[0] if pre_split_frame else None
        split_args = build_wt_split_args(
            window_id,
            split_cfg,
            default_profile=profile,
            default_workdir=workdir,
            wt_executable=wt_path,
        )
        run_fn(
            split_args,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        split_shells = _wait_for_new_pane_ready(
            hwnd,
            pre_split_shells,
            pre_split_img,
            timeout_seconds=min(15.0, max(2.0, overall_deadline - time.monotonic())),
            settle_ms=settle_ms,
            backend=backend,
        )
        tracked_shells |= split_shells
        active_pane = "split"

        pane2_cmds = _normalize_commands(split_cfg.commands)
        settled = True
        frame: (
            tuple[
                Image.Image,
                WindowInfo,
                list[str],
                tuple[int, int],
                tuple[int, int, int, int] | None,
            ]
            | None
        ) = None

        if primary_cmds:
            _focus_terminal_pane(
                window_id,
                "primary",
                split_direction=split_cfg.direction,
                wt_executable=wt_path,
                run_fn=run_fn,
            )
            active_pane = "primary"
            frame, primary_settled = _run_commands_in_active_pane(
                hwnd,
                primary_cmds,
                primary_shells,
                timeout_seconds=max(1.0, overall_deadline - time.monotonic()),
                settle_ms=settle_ms,
                backend=backend,
                ignore_active_processes=ignore_active_processes,
            )
            settled = settled and primary_settled
            if pane2_cmds:
                _focus_terminal_pane(
                    window_id,
                    "split",
                    split_direction=split_cfg.direction,
                    wt_executable=wt_path,
                    run_fn=run_fn,
                )
                active_pane = "split"
                frame, pane2_settled = _run_commands_in_active_pane(
                    hwnd,
                    pane2_cmds,
                    split_shells,
                    timeout_seconds=max(1.0, overall_deadline - time.monotonic()),
                    settle_ms=settle_ms,
                    backend=backend,
                    ignore_active_processes=ignore_active_processes,
                )
                settled = settled and pane2_settled
        elif pane2_cmds:
            frame, pane2_settled = _run_commands_in_active_pane(
                hwnd,
                pane2_cmds,
                split_shells,
                timeout_seconds=max(1.0, overall_deadline - time.monotonic()),
                settle_ms=settle_ms,
                backend=backend,
                ignore_active_processes=ignore_active_processes,
            )
            settled = settled and pane2_settled
        else:
            if focus_primary_if_idle:
                _focus_terminal_pane(
                    window_id,
                    "primary",
                    split_direction=split_cfg.direction,
                    wt_executable=wt_path,
                    run_fn=run_fn,
                )
                active_pane = "primary"
            frame = _try_capture_frame(hwnd, backend)
            if frame is None:
                frame = capture_window_image(
                    hwnd, crop_shadow=True, restore_minimized=False, backend=backend
                )

        assert frame is not None
        return frame, settled, split_shells, active_pane

    if primary_cmds:
        frame, settled = _run_commands_in_active_pane(
            hwnd,
            primary_cmds,
            primary_shells,
            timeout_seconds=max(1.0, overall_deadline - time.monotonic()),
            settle_ms=settle_ms,
            backend=backend,
            ignore_active_processes=ignore_active_processes,
        )
    else:
        frame = _try_capture_frame(hwnd, backend)
        if frame is None:
            frame = capture_window_image(
                hwnd, crop_shadow=True, restore_minimized=False, backend=backend
            )
        settled = True
    return frame, settled, split_shells, active_pane


_SESSION_LOCK = threading.Lock()
_SESSIONS: dict[str, TerminalSession] = {}


def _reap_expired_sessions(
    backend: Win32Backend,
    *,
    exclude_session_id: str | None = None,
) -> None:
    now = time.monotonic()
    to_close: list[TerminalSession] = []
    with _SESSION_LOCK:
        for sid, sess in list(_SESSIONS.items()):
            if sid == exclude_session_id:
                continue
            if not backend.is_window(sess.hwnd):
                _SESSIONS.pop(sid, None)
            elif (now - sess.last_used_at) > sess.idle_ttl_seconds:
                _SESSIONS.pop(sid, None)
                to_close.append(sess)
    for sess in to_close:
        try:
            close_terminal_window(sess.hwnd, backend)
        except Exception:
            pass


def _get_active_session(session_id: str, backend: Win32Backend) -> TerminalSession:
    _reap_expired_sessions(backend)
    with _SESSION_LOCK:
        sess = _SESSIONS.get(session_id)
    if sess is None:
        raise TerminalError(f"Unknown or closed terminal session_id {session_id!r}.")
    if not backend.is_window(sess.hwnd):
        with _SESSION_LOCK:
            _SESSIONS.pop(session_id, None)
        raise TerminalError(
            f"Terminal session {session_id!r} window (HWND {sess.hwnd}) is no longer open."
        )
    return sess


def close_all_terminal_sessions(backend: Win32Backend | None = None) -> int:
    """Close all active winshot-managed Windows Terminal sessions cleanly."""
    with _SESSION_LOCK:
        sessions = list(_SESSIONS.values())
        _SESSIONS.clear()
    if not sessions:
        return 0
    be = backend or get_default_backend()
    closed_count = 0
    for sess in sessions:
        try:
            if close_terminal_window(sess.hwnd, be):
                closed_count += 1
        except Exception:
            pass
    return closed_count


atexit.register(close_all_terminal_sessions)


def open_terminal_session(
    *,
    profile: str = "Windows PowerShell",
    workdir: str | None = None,
    cols: int = 120,
    rows: int = 30,
    split_pane: SplitPaneConfig | dict[str, Any] | None = None,
    env_prepend_path: str | Sequence[str] | None = None,
    commands: str | Sequence[str] = (),
    pos: str | None = None,
    timeout_seconds: float = 30.0,
    settle_ms: int = 400,
    idle_ttl_seconds: float = DEFAULT_SESSION_TTL_SECONDS,
    wait_mode: Literal["visual", "idle"] = "visual",
    capture: bool = False,
    include_text: bool = False,
    output_path: str | None = None,
    format: str = "png",
    include_base64: bool = False,
    backend: Win32Backend | None = None,
    popen_fn: Callable[..., Any] = subprocess.Popen,
    run_fn: Callable[..., Any] = subprocess.run,
) -> TerminalSessionOpenResult:
    """Spawn an isolated persistent Windows Terminal session managed by winshot."""
    be = backend or get_default_backend()
    be.ensure_dpi_aware()
    _reap_expired_sessions(be)

    wt_path = shutil.which("wt.exe")
    if wt_path is None:
        raise TerminalError(
            "Windows Terminal executable 'wt.exe' was not found on PATH. "
            "Install Windows Terminal from the Microsoft Store or winget "
            "(Microsoft.WindowsTerminal)."
        )

    split_cfg: SplitPaneConfig | None = None
    if split_pane is not None:
        split_cfg = (
            split_pane if isinstance(split_pane, SplitPaneConfig) else SplitPaneConfig(**split_pane)
        )

    primary_cmds = _normalize_commands(commands)
    prepend = _format_env_prepend_arg(env_prepend_path)
    if prepend and not is_powershell_profile(profile):
        primary_cmds = [_non_ps_path_prepend_command(profile, prepend), *primary_cmds]

    session_id = f"winshot_sess_{uuid.uuid4().hex[:10]}"
    start_time = time.monotonic()
    overall_deadline = start_time + max(2.0, timeout_seconds)
    warnings: list[str] = []

    before_hwnds = get_wt_windows(be)
    before_shells = snapshot_shell_pids(be)

    launch_args = build_wt_launch_args(
        session_id,
        profile=profile,
        workdir=workdir,
        cols=cols,
        rows=rows,
        pos=pos,
        env_prepend_path=prepend,
        wt_executable=wt_path,
    )
    popen_fn(launch_args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    hwnd = wait_for_new_wt_window(
        before_hwnds,
        timeout_seconds=min(15.0, max(3.0, overall_deadline - time.monotonic())),
        settle_ms=settle_ms,
        backend=be,
    )
    primary_shells = _find_new_terminal_shell_pids(before_shells, be)

    try:
        frame, settled, split_shells, active_pane = _setup_split_and_run_initial(
            window_id=session_id,
            hwnd=hwnd,
            profile=profile,
            workdir=workdir,
            primary_cmds=primary_cmds,
            split_cfg=split_cfg,
            primary_shells=primary_shells,
            overall_deadline=overall_deadline,
            settle_ms=settle_ms,
            wt_path=wt_path,
            backend=be,
            run_fn=run_fn,
            ignore_active_processes=(wait_mode == "visual"),
            focus_primary_if_idle=True,
        )
    except Exception:
        close_terminal_window(hwnd, be)
        raise

    if not settled:
        warnings.append(
            f"Terminal output did not fully stabilize before {timeout_seconds:.1f}s timeout."
        )

    now = time.monotonic()
    tracked_shells = primary_shells | split_shells
    session = TerminalSession(
        session_id=session_id,
        hwnd=hwnd,
        profile=profile,
        workdir=workdir,
        has_split_pane=split_cfg is not None,
        split_direction=split_cfg.direction if split_cfg else None,
        split_profile=(split_cfg.profile or profile) if split_cfg else None,
        active_pane=active_pane,
        primary_shell_pids=primary_shells,
        split_shell_pids=split_shells,
        tracked_shell_pids=tracked_shells,
        created_at=now,
        last_used_at=now,
        idle_ttl_seconds=max(10.0, idle_ttl_seconds),
        wt_executable=wt_path,
    )
    with _SESSION_LOCK:
        _SESSIONS[session_id] = session

    cap_result = (
        _finalize_frame_capture(
            frame,
            output_path=output_path,
            format=format,
            include_base64=include_base64,
            extra_warnings=warnings,
        )
        if capture
        else None
    )
    panes_text = read_terminal_panes(hwnd, be) if include_text else None
    active_procs = has_active_descendant_processes(tracked_shells, be)
    return TerminalSessionOpenResult(
        session=session,
        settled=settled,
        active_processes=active_procs,
        elapsed_seconds=time.monotonic() - start_time,
        capture=cap_result,
        panes_text=panes_text,
        warnings=warnings,
    )


def send_terminal_input(
    session_id: str,
    *,
    text: str | None = None,
    keys: Sequence[str] | None = None,
    press_enter: bool = True,
    pane: Literal["primary", "split"] | None = None,
    wait_mode: Literal["visual", "idle", "none"] = "visual",
    timeout_seconds: float = 15.0,
    settle_ms: int = 400,
    capture: bool = True,
    include_text: bool = True,
    output_path: str | None = None,
    format: str = "png",
    include_base64: bool = False,
    backend: Win32Backend | None = None,
    run_fn: Callable[..., Any] = subprocess.run,
) -> TerminalSendResult:
    """Send text and/or special keys to a winshot-managed Windows Terminal session."""
    if text is None and not keys and pane is None:
        raise ValueError("Provide at least one of 'text', 'keys', or 'pane'.")

    be = backend or get_default_backend()
    be.ensure_dpi_aware()
    session = _get_active_session(session_id, be)

    start_time = time.monotonic()
    warnings: list[str] = []

    target_pane: Literal["primary", "split"] = pane or session.active_pane
    if target_pane == "split" and not session.has_split_pane:
        raise TerminalError(f"Terminal session {session_id!r} does not have a split pane.")

    if pane is not None and pane != session.active_pane:
        _focus_terminal_pane(
            session.session_id,
            pane,
            split_direction=session.split_direction,
            wt_executable=session.wt_executable,
            run_fn=run_fn,
        )
        session.active_pane = pane

    baseline_frame = _try_capture_frame(session.hwnd, be) if wait_mode != "none" else None
    baseline_img = baseline_frame[0] if baseline_frame else None

    target_hwnd = find_input_site(session.hwnd, be)
    if text is not None:
        send_text_to_hwnd(target_hwnd, text, be, press_enter=press_enter)
    if keys:
        send_keys_to_hwnd(target_hwnd, keys, be)

    settled = True
    frame = baseline_frame
    if wait_mode != "none":
        time.sleep(0.12)
        pane_pids = (
            session.split_shell_pids
            if (target_pane == "split" and session.split_shell_pids)
            else session.primary_shell_pids or session.tracked_shell_pids
        )
        frame, settled = wait_until_settled(
            session.hwnd,
            tracked_shell_pids=pane_pids,
            timeout_seconds=timeout_seconds,
            settle_ms=settle_ms,
            backend=be,
            baseline_image=baseline_img,
            require_change_first=False,
            ignore_active_processes=(wait_mode == "visual"),
        )
        if not settled:
            warnings.append(
                f"Terminal output did not fully stabilize before {timeout_seconds:.1f}s timeout; "
                "captured latest rendered frame."
            )
    elif capture:
        time.sleep(0.05)
        frame = capture_window_image(
            session.hwnd, crop_shadow=True, restore_minimized=False, backend=be
        )

    session.last_used_at = time.monotonic()

    cap_result: CaptureResult | None = None
    if capture:
        if frame is None:
            frame = capture_window_image(
                session.hwnd, crop_shadow=True, restore_minimized=False, backend=be
            )
        cap_result = _finalize_frame_capture(
            frame,
            output_path=output_path,
            format=format,
            include_base64=include_base64,
            extra_warnings=warnings,
        )

    panes_text = read_terminal_panes(session.hwnd, be) if include_text else None
    active_procs = has_active_descendant_processes(session.tracked_shell_pids, be)
    return TerminalSendResult(
        session=session,
        pane=target_pane,
        wait_mode=wait_mode,
        settled=settled,
        active_processes=active_procs,
        elapsed_seconds=time.monotonic() - start_time,
        capture=cap_result,
        panes_text=panes_text,
        warnings=warnings,
    )


def capture_terminal_session(
    session_id: str,
    *,
    output_path: str | None = None,
    format: str = "png",
    include_base64: bool = False,
    include_text: bool = True,
    settle_ms: int = 0,
    timeout_seconds: float = 10.0,
    backend: Win32Backend | None = None,
) -> TerminalCaptureResult:
    """Capture a screenshot of an active winshot-managed Windows Terminal session."""
    be = backend or get_default_backend()
    be.ensure_dpi_aware()
    session = _get_active_session(session_id, be)

    start_time = time.monotonic()
    warnings: list[str] = []

    if settle_ms > 0:
        frame, settled = wait_until_settled(
            session.hwnd,
            tracked_shell_pids=session.tracked_shell_pids,
            timeout_seconds=timeout_seconds,
            settle_ms=settle_ms,
            backend=be,
            ignore_active_processes=True,
        )
        if not settled:
            warnings.append(
                f"Terminal output did not fully stabilize before {timeout_seconds:.1f}s timeout; "
                "captured latest rendered frame."
            )
    else:
        frame = capture_window_image(
            session.hwnd, crop_shadow=True, restore_minimized=False, backend=be
        )
        settled = True

    session.last_used_at = time.monotonic()
    cap_result = _finalize_frame_capture(
        frame,
        output_path=output_path,
        format=format,
        include_base64=include_base64,
        extra_warnings=warnings,
    )
    panes_text = read_terminal_panes(session.hwnd, be) if include_text else None
    active_procs = has_active_descendant_processes(session.tracked_shell_pids, be)
    return TerminalCaptureResult(
        session=session,
        capture=cap_result,
        settled=settled,
        active_processes=active_procs,
        elapsed_seconds=time.monotonic() - start_time,
        panes_text=panes_text,
        warnings=warnings,
    )


def read_terminal_session_text(
    session_id: str,
    *,
    pane: Literal["primary", "split", "all"] = "all",
    max_chars: int = 8000,
    tail_lines: int | None = None,
    backend: Win32Backend | None = None,
) -> TerminalReadResult:
    """Read raw text buffers from an active winshot-managed Windows Terminal session."""
    be = backend or get_default_backend()
    be.ensure_dpi_aware()
    session = _get_active_session(session_id, be)
    if pane == "split" and not session.has_split_pane:
        raise TerminalError(f"Terminal session {session_id!r} does not have a split pane.")

    start_time = time.monotonic()
    panes = read_terminal_panes(session.hwnd, be, max_chars=max_chars, tail_lines=tail_lines)
    if pane != "all":
        panes = {pane: panes[pane]} if pane in panes else {}
    session.last_used_at = time.monotonic()
    active_procs = has_active_descendant_processes(session.tracked_shell_pids, be)
    return TerminalReadResult(
        session=session,
        pane=pane,
        panes_text=panes,
        active_processes=active_procs,
        elapsed_seconds=time.monotonic() - start_time,
    )


def close_terminal_session(
    session_id: str,
    *,
    capture_final: bool = False,
    output_path: str | None = None,
    format: str = "png",
    include_base64: bool = False,
    backend: Win32Backend | None = None,
) -> TerminalCloseResult:
    """Close a winshot-managed Windows Terminal session cleanly."""
    be = backend or get_default_backend()
    be.ensure_dpi_aware()

    with _SESSION_LOCK:
        session = _SESSIONS.pop(session_id, None)
    if session is None:
        _reap_expired_sessions(be)
        raise TerminalError(f"Unknown or already closed terminal session_id {session_id!r}.")

    warnings: list[str] = []
    cap_result: CaptureResult | None = None
    if capture_final and be.is_window(session.hwnd):
        frame = capture_window_image(
            session.hwnd, crop_shadow=True, restore_minimized=False, backend=be
        )
        cap_result = _finalize_frame_capture(
            frame,
            output_path=output_path,
            format=format,
            include_base64=include_base64,
        )

    closed = close_terminal_window(session.hwnd, be)
    if not closed:
        warnings.append(
            f"Spawned Windows Terminal HWND {session.hwnd} did not close cleanly within timeout."
        )

    return TerminalCloseResult(
        session_id=session_id,
        hwnd=session.hwnd,
        closed=closed,
        capture=cap_result,
        warnings=warnings,
    )


def run_in_terminal_and_capture(
    commands: str | Sequence[str],
    profile: str = "Windows PowerShell",
    workdir: str | None = None,
    cols: int = 120,
    rows: int = 30,
    split_pane: SplitPaneConfig | dict[str, Any] | None = None,
    env_prepend_path: str | Sequence[str] | None = None,
    timeout_seconds: float = 30.0,
    settle_ms: int = 400,
    output_path: str | None = None,
    pos: str | None = None,
    format: str = "png",
    include_base64: bool = False,
    include_text: bool = True,
    wait_mode: Literal["idle", "visual"] = "idle",
    *,
    backend: Win32Backend | None = None,
    popen_fn: Callable[..., Any] = subprocess.Popen,
    run_fn: Callable[..., Any] = subprocess.run,
) -> TerminalRunResult:
    """Spawn an isolated Windows Terminal, run commands interactively, capture, and close."""
    be = backend or get_default_backend()
    be.ensure_dpi_aware()

    wt_path = shutil.which("wt.exe")
    if wt_path is None:
        raise TerminalError(
            "Windows Terminal executable 'wt.exe' was not found on PATH. "
            "Install Windows Terminal from the Microsoft Store or winget "
            "(Microsoft.WindowsTerminal)."
        )

    split_cfg: SplitPaneConfig | None = None
    if split_pane is not None:
        split_cfg = (
            split_pane if isinstance(split_pane, SplitPaneConfig) else SplitPaneConfig(**split_pane)
        )

    primary_cmds = _normalize_commands(commands)
    prepend = _format_env_prepend_arg(env_prepend_path)
    if prepend and not is_powershell_profile(profile):
        primary_cmds = [_non_ps_path_prepend_command(profile, prepend), *primary_cmds]

    window_id = f"winshot_{uuid.uuid4().hex[:10]}"
    start_time = time.monotonic()
    overall_deadline = start_time + max(2.0, timeout_seconds)
    warnings: list[str] = []

    before_hwnds = get_wt_windows(be)
    before_shells = snapshot_shell_pids(be)

    launch_args = build_wt_launch_args(
        window_id,
        profile=profile,
        workdir=workdir,
        cols=cols,
        rows=rows,
        pos=pos,
        env_prepend_path=prepend,
        wt_executable=wt_path,
    )
    popen_fn(launch_args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    hwnd = wait_for_new_wt_window(
        before_hwnds,
        timeout_seconds=min(15.0, max(3.0, overall_deadline - time.monotonic())),
        settle_ms=settle_ms,
        backend=be,
    )
    primary_shells = _find_new_terminal_shell_pids(before_shells, be)

    try:
        frame, settled, _split_shells, _active_pane = _setup_split_and_run_initial(
            window_id=window_id,
            hwnd=hwnd,
            profile=profile,
            workdir=workdir,
            primary_cmds=primary_cmds,
            split_cfg=split_cfg,
            primary_shells=primary_shells,
            overall_deadline=overall_deadline,
            settle_ms=settle_ms,
            wt_path=wt_path,
            backend=be,
            run_fn=run_fn,
            ignore_active_processes=(wait_mode == "visual"),
            focus_primary_if_idle=False,
        )

        if not settled:
            warnings.append(
                f"Terminal output did not fully stabilize before {timeout_seconds:.1f}s timeout; "
                "captured latest rendered frame."
            )

        capture_result = _finalize_frame_capture(
            frame,
            output_path=output_path,
            format=format,
            include_base64=include_base64,
            extra_warnings=warnings,
        )
        panes_text = read_terminal_panes(hwnd, be) if include_text else None
    finally:
        closed = close_terminal_window(hwnd, be)
        if not closed:
            warnings.append(
                f"Spawned Windows Terminal HWND {hwnd} did not close cleanly within timeout."
            )

    return TerminalRunResult(
        capture=capture_result,
        window_id=window_id,
        profile=profile,
        commands=primary_cmds,
        split_pane_used=split_cfg is not None,
        settled=settled,
        elapsed_seconds=time.monotonic() - start_time,
        panes_text=panes_text,
        warnings=warnings,
    )
