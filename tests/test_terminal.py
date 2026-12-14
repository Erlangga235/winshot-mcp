"""Unit tests for Windows Terminal arg builder, -EncodedCommand, UTF-16 input, and wait logic."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw

from tests.test_capture import FakeWin32Backend, FakeWindowRecord
from winshot._win32 import WM_CHAR, WM_CLOSE, WM_KEYDOWN, WM_KEYUP, ProcessInfo, Rect
from winshot.terminal import (
    WT_INPUT_SITE_CLASS,
    WT_WINDOW_CLASS,
    SplitPaneConfig,
    TerminalError,
    build_wt_launch_args,
    build_wt_move_focus_args,
    build_wt_split_args,
    capture_terminal_session,
    close_all_terminal_sessions,
    close_terminal_session,
    close_terminal_window,
    compute_frame_diff_ratio,
    encode_powershell_command,
    has_active_descendant_processes,
    open_terminal_session,
    read_terminal_session_text,
    run_in_terminal_and_capture,
    send_keys_to_hwnd,
    send_terminal_input,
    send_text_to_hwnd,
    wait_until_settled,
)


def test_encode_powershell_command_utf16le() -> None:
    script = "$env:PATH = 'C:\\tools;' + $env:PATH; Clear-Host"
    encoded = encode_powershell_command(script)
    decoded = base64.b64decode(encoded).decode("utf-16-le")
    assert decoded == script


def test_build_wt_launch_and_split_args_avoids_semicolon_issue() -> None:
    args = build_wt_launch_args(
        "winshot_abc123",
        profile="Windows PowerShell",
        workdir=r"C:\work",
        cols=134,
        rows=30,
        pos="20,20",
        env_prepend_path=r"C:\Program Files\Nmap;C:\bin's",
    )
    assert args[:8] == [
        "wt.exe",
        "-w",
        "winshot_abc123",
        "--pos",
        "20,20",
        "--size",
        "134,30",
        "-p",
    ]
    assert args[8] == "Windows PowerShell"
    assert "-d" in args and r"C:\work" in args
    assert "-EncodedCommand" in args
    b64 = args[args.index("-EncodedCommand") + 1]
    ps_text = base64.b64decode(b64).decode("utf-16-le")
    assert "C:\\Program Files\\Nmap;C:\\bin''s;" in ps_text

    split = SplitPaneConfig(
        direction="horizontal",
        profile="Ubuntu",
        commands=["sha256sum a b"],
        ratio=0.35,
    )
    split_args = build_wt_split_args("winshot_abc123", split, default_workdir=r"C:\work")
    assert split_args == [
        "wt.exe",
        "-w",
        "winshot_abc123",
        "split-pane",
        "-H",
        "-s",
        "0.35",
        "-p",
        "Ubuntu",
        "-d",
        r"C:\work",
    ]
    assert build_wt_move_focus_args("winshot_abc123", "first") == [
        "wt.exe",
        "-w",
        "winshot_abc123",
        "move-focus",
        "first",
    ]


def test_send_text_to_hwnd_supports_non_bmp_and_multiline() -> None:
    backend = FakeWin32Backend()
    # Includes ASCII, BMP check mark (\u2713), and non-BMP rocket emoji (\U0001f680)
    send_text_to_hwnd(1001, "echo ✓ 🚀\necho done\n", backend, char_delay=0.0)

    chars = [(msg, wparam) for (_, msg, wparam, _) in backend.posted_messages]
    assert all(msg == WM_CHAR for msg, _ in chars)
    # Two lines -> two single 0x0D Enter messages
    assert sum(1 for _, wp in chars if wp == 0x0D) == 2

    # Reconstruct UTF-16LE bytes excluding 0x0D separators
    raw_units = [wp for _, wp in chars if wp != 0x0D]
    rebuilt = b"".join(u.to_bytes(2, "little") for u in raw_units).decode("utf-16-le")
    assert rebuilt == "echo ✓ 🚀echo done"


def test_send_keys_to_hwnd_supports_control_and_nav_keys() -> None:
    backend = FakeWin32Backend()
    send_keys_to_hwnd(
        1001,
        ["ctrl+c", "ctrl-d", "tab", "esc", "up", "enter"],
        backend,
        key_delay=0.0,
    )

    assert backend.posted_messages == [
        (1001, WM_CHAR, 0x03, 0),
        (1001, WM_CHAR, 0x04, 0),
        (1001, WM_CHAR, 0x09, 0),
        (1001, WM_CHAR, 0x1B, 0),
        (1001, WM_KEYDOWN, 0x26, 0),
        (1001, WM_KEYUP, 0x26, 0),
        (1001, WM_CHAR, 0x0D, 0),
    ]

    with pytest.raises(ValueError, match="Unsupported key"):
        send_keys_to_hwnd(1001, ["f99"], backend, key_delay=0.0)


def test_compute_frame_diff_ratio_tolerates_cursor_blink() -> None:
    base = Image.new("RGB", (400, 300), (12, 12, 12))
    cursor_only = base.copy()
    draw = ImageDraw.Draw(cursor_only)
    draw.rectangle((10, 10, 18, 26), fill=(240, 240, 240))  # ~153 pixels = 0.00127
    ratio_cursor = compute_frame_diff_ratio(base, cursor_only)
    assert 0.0 < ratio_cursor < 0.002

    big_text = base.copy()
    ImageDraw.Draw(big_text).rectangle((10, 10, 250, 150), fill=(220, 220, 220))
    assert compute_frame_diff_ratio(base, big_text) > 0.20


def test_has_active_descendant_processes() -> None:
    backend = FakeWin32Backend()
    backend.processes = [
        ProcessInfo(10, 1, "WindowsTerminal.exe"),
        ProcessInfo(20, 10, "powershell.exe"),
        ProcessInfo(30, 20, "OpenConsole.exe"),
        ProcessInfo(40, 20, "nmap.exe"),
    ]
    assert has_active_descendant_processes({20}, backend) is True

    # Remove nmap.exe -> only OpenConsole remains (ignored infrastructure)
    backend.processes = backend.processes[:-1]
    assert has_active_descendant_processes({20}, backend) is False

    # WSL2 session tree (wsl.exe -> wsl.exe -> wslhost.exe) should also read as idle
    backend.processes = [
        ProcessInfo(10, 1, "WindowsTerminal.exe"),
        ProcessInfo(50, 10, "wsl.exe"),
        ProcessInfo(51, 50, "wsl.exe"),
        ProcessInfo(52, 51, "wslhost.exe"),
    ]
    assert has_active_descendant_processes({50, 51}, backend) is False

    # Whereas wsl.exe launched from PowerShell IS an active child process
    backend.processes.append(ProcessInfo(60, 20, "wsl.exe"))
    assert has_active_descendant_processes({20}, backend) is True


def test_wait_until_settled_waits_for_idle_and_stable_frames(monkeypatch: Any) -> None:
    frames: list[bytes] = []
    # Frame 0: initial content
    im0 = Image.new("RGB", (100, 80), (15, 15, 15))
    ImageDraw.Draw(im0).rectangle((5, 5, 40, 20), fill=(200, 200, 200))
    # Frame 1: changed output
    im1 = im0.copy()
    ImageDraw.Draw(im1).rectangle((5, 25, 80, 50), fill=(100, 220, 100))
    # Frames 2..N: same as im1 (settled)
    for im in (im0, im1, im1, im1, im1):
        rgba = im.convert("RGBA").tobytes("raw", "BGRA")
        frames.append(rgba)

    class SequenceBackend(FakeWin32Backend):
        def __init__(self) -> None:
            super().__init__(
                [
                    FakeWindowRecord(
                        hwnd=55,
                        class_name=WT_WINDOW_CLASS,
                        title="PowerShell",
                        pid=10,
                        process_name="WindowsTerminal.exe",
                        rect=Rect(0, 0, 100, 80),
                        extended_bounds=Rect(0, 0, 100, 80),
                        children=[56],
                    )
                ]
            )
            self.call_idx = 0
            self.processes = [
                ProcessInfo(10, 1, "WindowsTerminal.exe"),
                ProcessInfo(20, 10, "powershell.exe"),
                ProcessInfo(30, 20, "nmap.exe"),  # busy on initial polls
            ]

        def get_dibits_bgra(self, mem_dc: int, bitmap: int, width: int, height: int) -> bytes:
            idx = min(self.call_idx, len(frames) - 1)
            self.call_idx += 1
            if self.call_idx >= 2:
                # Child command finished
                self.processes = self.processes[:2]
            return frames[idx]

    be = SequenceBackend()
    monkeypatch.setattr("time.sleep", lambda _s: None)
    clock = [0.0]

    def fake_mono() -> float:
        clock[0] += 0.12
        return clock[0]

    monkeypatch.setattr("time.monotonic", fake_mono)

    frame, settled = wait_until_settled(
        55,
        tracked_shell_pids={20},
        timeout_seconds=5.0,
        settle_ms=200,
        backend=be,
        poll_interval=0.05,
    )
    assert settled is True
    assert frame[0].size == (100, 80)


def test_run_in_terminal_and_capture_isolated_lifecycle(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """Verify full run_in_terminal_and_capture spawns, types, splits, and closes only its HWND."""
    existing_wt = FakeWindowRecord(
        hwnd=111,
        class_name=WT_WINDOW_CLASS,
        title="User Terminal",
        pid=10,
        process_name="WindowsTerminal.exe",
        rect=Rect(0, 0, 200, 150),
        extended_bounds=Rect(0, 0, 200, 150),
    )

    class LifecycleBackend(FakeWin32Backend):
        def get_class_name(self, hwnd: int) -> str:
            if hwnd == 223:
                return WT_INPUT_SITE_CLASS
            return super().get_class_name(hwnd)

        def post_message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> bool:
            super().post_message(hwnd, msg, wparam, lparam)
            if msg == WM_CLOSE and hwnd == 222:
                self.windows.pop(222, None)
            return True

        def get_dibits_bgra(self, mem_dc: int, bitmap: int, width: int, height: int) -> bytes:
            im = Image.new("RGB", (width, height), (20, 20, 25))
            bar_w = min(width - 10, 20 + len(self.posted_messages) * 4)
            ImageDraw.Draw(im).rectangle((10, 10, bar_w, 40), fill=(80, 220, 120))
            return im.convert("RGBA").tobytes("raw", "BGRA")

    be = LifecycleBackend([existing_wt])
    be.processes = [
        ProcessInfo(10, 1, "WindowsTerminal.exe"),
        ProcessInfo(20, 10, "powershell.exe"),
    ]
    spawned_calls: list[list[str]] = []

    def fake_popen(args: list[str], **_kwargs: Any) -> None:
        spawned_calls.append(args)
        be.windows[222] = FakeWindowRecord(
            hwnd=222,
            class_name=WT_WINDOW_CLASS,
            title="Spawned Terminal",
            pid=10,
            process_name="WindowsTerminal.exe",
            rect=Rect(0, 0, 220, 160),
            extended_bounds=Rect(4, 0, 216, 156),
            children=[223],
        )
        be.processes.append(ProcessInfo(21, 10, "powershell.exe"))

    split_calls: list[list[str]] = []

    def fake_run(args: list[str], **_kwargs: Any) -> None:
        split_calls.append(args)
        be.processes.append(ProcessInfo(22, 10, "wsl.exe"))

    monkeypatch.setattr(
        "shutil.which", lambda exe: r"C:\Windows\wt.exe" if exe == "wt.exe" else None
    )
    monkeypatch.setattr("time.sleep", lambda _s: None)
    tick = [0.0]

    def fake_mono() -> float:
        tick[0] += 0.15
        return tick[0]

    monkeypatch.setattr("time.monotonic", fake_mono)

    out_file = tmp_path / "wt_split.png"
    res = run_in_terminal_and_capture(
        commands="Get-Date",
        profile="Windows PowerShell",
        split_pane=SplitPaneConfig(
            direction="horizontal",
            profile="Ubuntu",
            commands=["uname -a"],
            ratio=0.35,
        ),
        timeout_seconds=10.0,
        settle_ms=200,
        output_path=str(out_file),
        backend=be,
        popen_fn=fake_popen,
        run_fn=fake_run,
    )

    assert len(spawned_calls) == 1
    assert len(split_calls) == 3
    assert "split-pane" in split_calls[0]
    assert split_calls[1][-2:] == ["move-focus", "first"]
    assert split_calls[2][-2:] == ["move-focus", "down"]
    assert out_file.exists()
    assert res.split_pane_used is True
    assert res.settled is True
    assert res.capture.width == 212
    assert res.capture.height == 156
    # Spawned window 222 was closed; pre-existing user window 111 remained untouched!
    assert 222 not in be.windows
    assert 111 in be.windows
    assert close_terminal_window(222, be) is True


def test_terminal_session_open_send_capture_close_and_ttl(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """Verify stateful session lifecycle, pane switching, active server wait_mode, and TTL reap."""
    close_all_terminal_sessions()

    existing_wt = FakeWindowRecord(
        hwnd=111,
        class_name=WT_WINDOW_CLASS,
        title="User Terminal",
        pid=10,
        process_name="WindowsTerminal.exe",
        rect=Rect(0, 0, 200, 150),
        extended_bounds=Rect(0, 0, 200, 150),
    )

    class SessionBackend(FakeWin32Backend):
        def get_class_name(self, hwnd: int) -> str:
            if hwnd in (334, 445):
                return WT_INPUT_SITE_CLASS
            return super().get_class_name(hwnd)

        def post_message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> bool:
            super().post_message(hwnd, msg, wparam, lparam)
            if msg == WM_CLOSE and hwnd in (333, 444):
                self.windows.pop(hwnd, None)
            return True

        def get_dibits_bgra(self, mem_dc: int, bitmap: int, width: int, height: int) -> bytes:
            im = Image.new("RGB", (width, height), (20, 20, 25))
            bar_w = min(width - 10, 20 + len(self.posted_messages) * 3)
            ImageDraw.Draw(im).rectangle((10, 10, bar_w, 40), fill=(90, 200, 240))
            return im.convert("RGBA").tobytes("raw", "BGRA")

    be = SessionBackend([existing_wt])
    be.processes = [
        ProcessInfo(10, 1, "WindowsTerminal.exe"),
        ProcessInfo(20, 10, "powershell.exe"),
    ]
    next_hwnd = [333]
    next_shell_pid = [31]
    run_calls: list[list[str]] = []

    def fake_popen(_args: list[str], **_kwargs: Any) -> None:
        hwnd = next_hwnd[0]
        next_hwnd[0] += 111
        be.windows[hwnd] = FakeWindowRecord(
            hwnd=hwnd,
            class_name=WT_WINDOW_CLASS,
            title=f"Session {hwnd}",
            pid=10,
            process_name="WindowsTerminal.exe",
            rect=Rect(0, 0, 220, 160),
            extended_bounds=Rect(4, 0, 216, 156),
            children=[hwnd + 1],
        )
        be.processes.append(ProcessInfo(next_shell_pid[0], 10, "powershell.exe"))
        next_shell_pid[0] += 1

    def fake_run(args: list[str], **_kwargs: Any) -> None:
        run_calls.append(args)
        if "split-pane" in args:
            be.processes.append(ProcessInfo(next_shell_pid[0], 10, "powershell.exe"))
            next_shell_pid[0] += 1

    monkeypatch.setattr(
        "shutil.which", lambda exe: r"C:\Windows\wt.exe" if exe == "wt.exe" else None
    )
    monkeypatch.setattr("time.sleep", lambda _s: None)
    tick = [0.0]

    def fake_mono() -> float:
        tick[0] += 0.15
        return tick[0]

    monkeypatch.setattr("time.monotonic", fake_mono)

    try:
        opened = open_terminal_session(
            profile="Windows PowerShell",
            split_pane=SplitPaneConfig(direction="vertical", ratio=0.5),
            idle_ttl_seconds=10.0,
            capture=True,
            output_path=str(tmp_path / "open.png"),
            backend=be,
            popen_fn=fake_popen,
            run_fn=fake_run,
        )
        sid = opened.session.session_id
        assert opened.session.hwnd == 333
        assert opened.session.has_split_pane is True
        assert opened.session.active_pane == "primary"
        assert opened.capture is not None
        assert (tmp_path / "open.png").exists()
        assert run_calls[0][-6:-4] == ["split-pane", "-V"]
        assert run_calls[1][-2:] == ["move-focus", "first"]

        # Simulate a blocking server running in pane 1; wait_mode="visual" still settles!
        be.processes.append(ProcessInfo(99, 31, "python.exe"))
        be.pane_texts = [
            "PS> python server.py\nListening on 127.0.0.1:9000",
            "PS> python client.py\nReply: OK",
        ]
        send1 = send_terminal_input(
            sid,
            text="python server.py",
            wait_mode="visual",
            output_path=str(tmp_path / "server.png"),
            backend=be,
            run_fn=fake_run,
        )
        assert send1.settled is True
        assert send1.active_processes is True
        assert send1.pane == "primary"
        assert send1.panes_text == {
            "primary": "PS> python server.py\nListening on 127.0.0.1:9000",
            "split": "PS> python client.py\nReply: OK",
        }

        read_split = read_terminal_session_text(sid, pane="split", tail_lines=1, backend=be)
        assert read_split.panes_text == {"split": "Reply: OK"}
        assert read_split.to_dict()["text"] == "Reply: OK"

        # Switch to split pane and send text + Ctrl+C
        send2 = send_terminal_input(
            sid,
            text="python client.py",
            keys=["ctrl+c"],
            pane="split",
            wait_mode="visual",
            output_path=str(tmp_path / "client.png"),
            backend=be,
            run_fn=fake_run,
        )
        assert send2.pane == "split"
        assert run_calls[-1][-2:] == ["move-focus", "right"]
        assert (334, WM_CHAR, 0x03, 0) in be.posted_messages

        cap = capture_terminal_session(
            sid,
            output_path=str(tmp_path / "mid.png"),
            settle_ms=150,
            backend=be,
        )
        assert cap.capture.width == 212
        assert (tmp_path / "mid.png").exists()

        closed = close_terminal_session(
            sid,
            capture_final=True,
            output_path=str(tmp_path / "final.png"),
            backend=be,
        )
        assert closed.closed is True
        assert closed.capture is not None
        assert 333 not in be.windows
        assert 111 in be.windows

        with pytest.raises(TerminalError, match="Unknown or closed"):
            send_terminal_input(sid, text="echo nope", backend=be, run_fn=fake_run)

        # Open a second session and advance clock past idle_ttl_seconds -> auto-reaped!
        opened2 = open_terminal_session(
            idle_ttl_seconds=10.0,
            backend=be,
            popen_fn=fake_popen,
            run_fn=fake_run,
        )
        assert opened2.session.hwnd == 444
        tick[0] += 25.0
        with pytest.raises(TerminalError, match="Unknown or closed"):
            capture_terminal_session(opened2.session.session_id, backend=be)
        assert 444 not in be.windows
        assert 111 in be.windows
    finally:
        close_all_terminal_sessions(backend=be)
