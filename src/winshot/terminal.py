"""Isolated Windows Terminal (wt.exe) automation, UTF-16 input, and deterministic waiting."""

from __future__ import annotations

import base64
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Sequence

from PIL import Image, ImageChops

from ._win32 import (
    WM_CHAR,
    WM_CLOSE,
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
IGNORED_CHILD_EXES = frozenset({"conhost.exe", "openconsole.exe"})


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
        if self.warnings:
            existing = data.get("warnings", [])
            data["warnings"] = list(dict.fromkeys([*existing, *self.warnings]))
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
    char_delay: float = 0.001,
) -> None:
    """Send text via UTF-16LE ``WM_CHAR`` messages (safe for non-BMP Unicode & multiline)."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if len(lines) > 1 and lines[-1] == "":
        lines = lines[:-1]

    for line in lines:
        utf16_bytes = line.encode("utf-16-le")
        for idx in range(0, len(utf16_bytes), 2):
            code_unit = int.from_bytes(utf16_bytes[idx : idx + 2], "little")
            backend.post_message(target_hwnd, WM_CHAR, code_unit, 0)
            if char_delay > 0:
                time.sleep(char_delay)
        if press_enter:
            time.sleep(0.02)
            backend.post_message(target_hwnd, WM_CHAR, 0x0D, 0)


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
    children_by_parent: dict[int, list[tuple[int, str]]] = {}
    for proc in processes:
        children_by_parent.setdefault(proc.parent_pid, []).append((proc.pid, proc.exe_name.lower()))

    stack = list(tracked_shell_pids)
    visited = set(tracked_shell_pids)
    while stack:
        pid = stack.pop()
        for child_pid, child_exe in children_by_parent.get(pid, ()):
            if child_exe not in IGNORED_CHILD_EXES:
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
        busy = has_active_descendant_processes(tracked_shell_pids, backend)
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
        )

    target = find_input_site(hwnd, backend)
    baseline_frame = _try_capture_frame(hwnd, backend)
    baseline_img = baseline_frame[0] if baseline_frame else None
    last_frame = baseline_frame

    for cmd in commands:
        deadline_remaining = max(1.0, timeout_seconds)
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
        )
        baseline_img = frame[0]
        last_frame = frame
        if not settled:
            return frame, False

    assert last_frame is not None
    return last_frame, True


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
    tracked_shells = _find_new_terminal_shell_pids(before_shells, be)

    try:
        frame, settled = _run_commands_in_active_pane(
            hwnd,
            primary_cmds,
            tracked_shells,
            timeout_seconds=max(1.0, overall_deadline - time.monotonic()),
            settle_ms=settle_ms,
            backend=be,
        )

        if split_cfg is not None:
            pre_split_shells = snapshot_shell_pids(be)
            pre_split_img = frame[0]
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
            pane2_shells = _wait_for_new_pane_ready(
                hwnd,
                pre_split_shells,
                pre_split_img,
                timeout_seconds=min(15.0, max(2.0, overall_deadline - time.monotonic())),
                settle_ms=settle_ms,
                backend=be,
            )
            tracked_shells |= pane2_shells

            pane2_cmds = _normalize_commands(split_cfg.commands)
            if pane2_cmds:
                frame, pane2_settled = _run_commands_in_active_pane(
                    hwnd,
                    pane2_cmds,
                    tracked_shells,
                    timeout_seconds=max(1.0, overall_deadline - time.monotonic()),
                    settle_ms=settle_ms,
                    backend=be,
                )
                settled = settled and pane2_settled
            else:
                frame, pane2_settled = wait_until_settled(
                    hwnd,
                    tracked_shell_pids=tracked_shells,
                    timeout_seconds=max(1.0, overall_deadline - time.monotonic()),
                    settle_ms=settle_ms,
                    backend=be,
                )
                settled = settled and pane2_settled

        if not settled:
            warnings.append(
                f"Terminal output did not fully stabilize before {timeout_seconds:.1f}s timeout; "
                "captured latest rendered frame."
            )

        img, info, cap_warnings, uncropped_size, crop_box = frame
        resolved_path = resolve_output_path(output_path, format, prefix="winshot_wt")
        fmt_upper = "JPEG" if format.lower() in ("jpg", "jpeg") else format.upper()
        img.save(resolved_path, format=fmt_upper)
        b64 = encode_image_base64(img, format) if include_base64 else None

        capture_result = CaptureResult(
            output_path=str(resolved_path.resolve()),
            format="jpeg" if format.lower() == "jpg" else format.lower(),
            width=img.width,
            height=img.height,
            uncropped_size=uncropped_size,
            crop_box=crop_box,
            cropped_shadow=crop_box is not None,
            window=info,
            warnings=[*cap_warnings, *warnings],
            base64_data=b64,
        )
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
        warnings=warnings,
    )
