"""Unit tests for the CLI (`winshot`/`wincap`) and stdio MCP server (`winshot-mcp`)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from winshot import cli, server
from winshot._win32 import Rect
from winshot.capture import CaptureResult, WindowInfo
from winshot.terminal import TerminalRunResult


def _sample_window() -> WindowInfo:
    return WindowInfo(
        hwnd=12345,
        class_name="CASCADIA_HOSTING_WINDOW_CLASS",
        title="Windows PowerShell",
        pid=4321,
        process_name="WindowsTerminal.exe",
        rect=Rect(0, 0, 820, 610),
        extended_bounds=Rect(8, 0, 812, 602),
        is_visible=True,
        is_minimized=False,
        is_cloaked=False,
    )


def test_mcp_server_registers_expected_tools_and_schemas() -> None:
    tools = asyncio.run(server.mcp.list_tools())
    by_name = {t.name: t for t in tools}
    assert set(by_name) == {
        "list_windows",
        "capture_window",
        "run_in_terminal_and_capture",
    }

    lw_props = by_name["list_windows"].input_schema["properties"]
    assert {"filter_class", "filter_title", "visible_only", "include_cloaked"} <= set(lw_props)

    cw_props = by_name["capture_window"].input_schema["properties"]
    assert {"hwnd", "title_pattern", "process_name", "output_path", "crop_shadow", "format"} <= set(
        cw_props
    )

    rt_props = by_name["run_in_terminal_and_capture"].input_schema["properties"]
    assert {
        "commands",
        "profile",
        "workdir",
        "cols",
        "rows",
        "split_pane",
        "env_prepend_path",
        "timeout_seconds",
        "settle_ms",
        "output_path",
    } <= set(rt_props)


def test_mcp_capture_window_with_include_image(monkeypatch: Any, tmp_path: Path) -> None:
    png_path = tmp_path / "demo.png"
    Image.new("RGB", (40, 30), (10, 120, 200)).save(png_path, format="PNG")

    fake_res = CaptureResult(
        output_path=str(png_path),
        format="png",
        width=40,
        height=30,
        uncropped_size=(48, 38),
        crop_box=(4, 0, 44, 30),
        cropped_shadow=True,
        window=_sample_window(),
    )
    monkeypatch.setattr(server, "_capture_window", lambda **_kwargs: fake_res)

    result = asyncio.run(server.capture_window(hwnd=12345, include_image=True))
    assert len(result.content) == 2
    assert result.content[0].type == "text"
    assert result.content[1].type == "image"
    assert result.content[1].mime_type == "image/png"
    parsed = json.loads(result.content[0].text)
    assert parsed["output_path"] == str(png_path)
    assert parsed["width"] == 40


def test_mcp_list_windows_and_run_in_terminal(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setattr(server, "_list_windows", lambda **_kwargs: [_sample_window()])
    lw_res = asyncio.run(server.list_windows(filter_class="CASCADIA"))
    assert lw_res.structured_content is not None
    assert lw_res.structured_content["count"] == 1

    png_path = tmp_path / "wt.png"
    Image.new("RGB", (100, 60), (0, 0, 0)).save(png_path, format="PNG")
    cap = CaptureResult(
        output_path=str(png_path),
        format="png",
        width=100,
        height=60,
        uncropped_size=(100, 60),
        crop_box=None,
        cropped_shadow=False,
        window=_sample_window(),
    )
    run_res = TerminalRunResult(
        capture=cap,
        window_id="winshot_test",
        profile="Windows PowerShell",
        commands=["echo hi"],
        split_pane_used=True,
        settled=True,
        elapsed_seconds=1.25,
    )
    monkeypatch.setattr(server, "_run_in_terminal_and_capture", lambda **_kwargs: run_res)

    rt_res = asyncio.run(
        server.run_in_terminal_and_capture(
            commands=["echo hi"],
            split_pane=server.SplitPaneSchema(
                direction="horizontal",
                profile="Ubuntu",
                commands="uname -a",
                ratio=0.35,
            ),
        )
    )
    assert rt_res.structured_content is not None
    assert rt_res.structured_content["terminal"]["split_pane_used"] is True


def test_cli_list_capture_run_json(
    monkeypatch: Any,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(cli, "list_windows", lambda **_kwargs: [_sample_window()])
    assert cli.main(["list", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["count"] == 1

    png_path = tmp_path / "cli.png"
    Image.new("RGB", (50, 40), (30, 40, 50)).save(png_path, format="PNG")
    cap = CaptureResult(
        output_path=str(png_path),
        format="png",
        width=50,
        height=40,
        uncropped_size=(58, 48),
        crop_box=(4, 0, 54, 40),
        cropped_shadow=True,
        window=_sample_window(),
    )
    monkeypatch.setattr(cli, "capture_window", lambda **_kwargs: cap)
    assert cli.main(["capture", "--process", "WindowsTerminal.exe", "--json"]) == 0
    cap_data = json.loads(capsys.readouterr().out)
    assert cap_data["width"] == 50

    run_res = TerminalRunResult(
        capture=cap,
        window_id="winshot_cli",
        profile="Windows PowerShell",
        commands=["Get-Date"],
        split_pane_used=False,
        settled=True,
        elapsed_seconds=0.9,
    )
    monkeypatch.setattr(cli, "run_in_terminal_and_capture", lambda **_kwargs: run_res)
    assert cli.main(["run", "--json", "--", "Get-Date"]) == 0
    run_data = json.loads(capsys.readouterr().out)
    assert run_data["terminal"]["window_id"] == "winshot_cli"
