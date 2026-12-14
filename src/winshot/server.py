"""stdio MCP Server (`winshot-mcp`) for AI terminal lab automation and offscreen capture."""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Annotated, Any, Literal, Optional, Union

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from . import __version__
from .capture import capture_window as _capture_window
from .capture import list_windows as _list_windows
from .terminal import DEFAULT_SESSION_TTL_SECONDS, SplitPaneConfig
from .terminal import capture_terminal_session as _capture_terminal_session
from .terminal import close_terminal_session as _close_terminal_session
from .terminal import open_terminal_session as _open_terminal_session
from .terminal import read_terminal_session_text as _read_terminal_session_text
from .terminal import run_in_terminal_and_capture as _run_in_terminal_and_capture
from .terminal import send_terminal_input as _send_terminal_input

mcp = MCPServer(
    "winshot_mcp",
    instructions=(
        "AI Terminal Lab & Assignment Automation MCP server for Windows 11. "
        "Use terminal_open / terminal_send / terminal_read / terminal_capture / terminal_close "
        "for stateful multi-step labs, interactive REPLs, and live client-server split-pane demos "
        "(use wait_mode='visual' when a background server remains running). "
        "Use run_in_terminal_and_capture for one-shot isolated terminal verification and "
        "report-ready screenshots. Use list_windows and capture_window to inspect and "
        "capture any desktop or GUI lab app offscreen without stealing focus."
    ),
)


class SplitPaneSchema(BaseModel):
    """Schema for configuring a secondary split pane inside Windows Terminal."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    direction: Literal["horizontal", "vertical"] = Field(
        default="horizontal",
        description="Split orientation: 'horizontal' (wt -H) or 'vertical' (wt -V).",
    )
    profile: Optional[str] = Field(
        default=None,
        description=(
            "Windows Terminal profile for the second pane (e.g. 'Ubuntu', "
            "'Windows PowerShell'). Defaults to the primary profile."
        ),
    )
    commands: Union[str, list[str]] = Field(
        default_factory=list,
        description="Command or list of commands to run interactively in the second pane.",
    )
    ratio: float = Field(
        default=0.5,
        ge=0.05,
        le=0.95,
        description="Fraction of the pane allocated to the new split (0.05-0.95, e.g. 0.35).",
    )
    workdir: Optional[str] = Field(
        default=None,
        description="Optional starting directory for the second pane. Defaults to primary workdir.",
    )


def _raise_tool_error(exc: Exception) -> None:
    raise ToolError(f"{type(exc).__name__}: {exc}") from exc


def _build_image_tool_result(
    payload: dict[str, Any],
    output_path: str | None,
    *,
    include_image: bool,
) -> CallToolResult:
    content: list[TextContent | ImageContent] = [
        TextContent(type="text", text=json.dumps(payload, indent=2))
    ]
    if include_image and output_path is not None:
        content.append(Image(path=output_path).to_image_content())
    return CallToolResult(content=content, structured_content=payload)


def _split_cfg_from_schema(split_pane: Optional[SplitPaneSchema]) -> Optional[SplitPaneConfig]:
    if split_pane is None:
        return None
    return SplitPaneConfig(
        direction=split_pane.direction,
        profile=split_pane.profile,
        commands=split_pane.commands,
        ratio=split_pane.ratio,
        workdir=split_pane.workdir,
    )


@mcp.tool(
    name="list_windows",
    title="List Windows 11 Top-Level Windows",
    annotations=ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
async def list_windows(
    filter_class: Annotated[
        Optional[str],
        Field(
            description=(
                "Optional case-insensitive substring filter on Win32 class name "
                "(e.g. 'CASCADIA_HOSTING_WINDOW_CLASS')."
            )
        ),
    ] = None,
    filter_title: Annotated[
        Optional[str],
        Field(description="Optional case-insensitive substring filter on window title."),
    ] = None,
    visible_only: Annotated[
        bool,
        Field(description="Only include visible, uncloaked windows (default true)."),
    ] = True,
    include_cloaked: Annotated[
        bool,
        Field(
            description="Include DWM-cloaked UWP/virtual-desktop windows when visible_only is true."
        ),
    ] = False,
) -> CallToolResult:
    """List visible top-level windows with HWND, class, title, PID, process, and DWM bounds."""
    try:
        windows = await asyncio.to_thread(
            _list_windows,
            filter_class=filter_class,
            filter_title=filter_title,
            visible_only=visible_only,
            include_cloaked=include_cloaked,
        )
        payload: dict[str, Any] = {
            "count": len(windows),
            "windows": [w.to_dict() for w in windows],
        }
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(payload, indent=2))],
            structured_content=payload,
        )
    except Exception as exc:
        _raise_tool_error(exc)


@mcp.tool(
    name="capture_window",
    title="Capture Desktop Window Offscreen",
    annotations=ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
async def capture_window(
    hwnd: Annotated[
        Optional[int],
        Field(description="Target window HWND (decimal integer from list_windows).", ge=1),
    ] = None,
    title_pattern: Annotated[
        Optional[str],
        Field(description="Case-insensitive regex on window title (e.g. 'Wireshark|PowerShell')."),
    ] = None,
    process_name: Annotated[
        Optional[str],
        Field(description="Target executable name (e.g. 'WindowsTerminal.exe', 'notepad')."),
    ] = None,
    output_path: Annotated[
        Optional[str],
        Field(
            description=(
                "Destination image file path. Defaults to a timestamped file under "
                "the system temp winshot directory."
            )
        ),
    ] = None,
    crop_shadow: Annotated[
        bool,
        Field(
            description=(
                "Crop invisible Windows 11 DWM resize-shadow padding using "
                "DWMWA_EXTENDED_FRAME_BOUNDS."
            )
        ),
    ] = True,
    format: Annotated[
        Literal["png", "jpeg", "webp", "bmp"],
        Field(description="Output image format ('png', 'jpeg', 'webp', or 'bmp')."),
    ] = "png",
    restore_minimized: Annotated[
        bool,
        Field(
            description=(
                "Automatically restore minimized (IsIconic) windows before capture "
                "with a warning in metadata."
            )
        ),
    ] = True,
    include_image: Annotated[
        bool,
        Field(
            description=(
                "Attach the captured image as an MCP ImageContent block in addition to "
                "file path and metadata."
            )
        ),
    ] = False,
    include_base64: Annotated[
        bool,
        Field(description="Include base64-encoded image bytes in the JSON payload."),
    ] = False,
) -> CallToolResult:
    """Capture a matching desktop window offscreen via PrintWindow(PW_RENDERFULLCONTENT)."""
    try:
        result = await asyncio.to_thread(
            _capture_window,
            hwnd=hwnd,
            title_pattern=title_pattern,
            process_name=process_name,
            output_path=output_path,
            crop_shadow=crop_shadow,
            format=format,
            restore_minimized=restore_minimized,
            include_base64=include_base64,
        )
        payload = result.to_dict(include_base64=include_base64)
        return _build_image_tool_result(
            payload,
            result.output_path,
            include_image=include_image,
        )
    except Exception as exc:
        _raise_tool_error(exc)


@mcp.tool(
    name="run_in_terminal_and_capture",
    title="Run Commands in Isolated Windows Terminal and Capture",
    annotations=ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=True,
    ),
)
async def run_in_terminal_and_capture(
    commands: Annotated[
        Union[str, list[str]],
        Field(
            description=(
                "Command string (supports multiline) or ordered list of commands "
                "to execute interactively."
            )
        ),
    ],
    profile: Annotated[
        str,
        Field(
            description=(
                "Windows Terminal profile name (e.g. 'Windows PowerShell', "
                "'PowerShell', 'Ubuntu', 'Command Prompt')."
            )
        ),
    ] = "Windows PowerShell",
    workdir: Annotated[
        Optional[str],
        Field(description="Starting working directory passed via wt.exe -d."),
    ] = None,
    cols: Annotated[
        int,
        Field(description="Terminal column width (20-400).", ge=20, le=400),
    ] = 120,
    rows: Annotated[
        int,
        Field(description="Terminal row height (5-150).", ge=5, le=150),
    ] = 30,
    split_pane: Annotated[
        Optional[SplitPaneSchema],
        Field(
            description=(
                "Optional split-pane configuration (e.g. horizontal PowerShell + Ubuntu WSL)."
            )
        ),
    ] = None,
    env_prepend_path: Annotated[
        Optional[Union[str, list[str]]],
        Field(
            description=(
                "Directory path (or list of paths) prepended to PATH safely without "
                "wt.exe ';' parsing conflicts."
            )
        ),
    ] = None,
    timeout_seconds: Annotated[
        float,
        Field(
            description=(
                "Maximum total seconds to wait for window spawn, command completion, "
                "and frame stabilization."
            ),
            ge=2.0,
            le=300.0,
        ),
    ] = 30.0,
    settle_ms: Annotated[
        int,
        Field(
            description=(
                "Milliseconds of visual frame stability (cursor-blink tolerant) after "
                "child processes become idle."
            ),
            ge=100,
            le=10000,
        ),
    ] = 400,
    output_path: Annotated[
        Optional[str],
        Field(
            description=(
                "Destination screenshot file path. Defaults to a timestamped file under "
                "the system temp winshot directory."
            )
        ),
    ] = None,
    pos: Annotated[
        Optional[str],
        Field(description="Optional window x,y position passed to wt.exe --pos (e.g. '20,20')."),
    ] = None,
    format: Annotated[
        Literal["png", "jpeg", "webp", "bmp"],
        Field(description="Output image format ('png', 'jpeg', 'webp', or 'bmp')."),
    ] = "png",
    include_image: Annotated[
        bool,
        Field(
            description=(
                "Attach the captured image as an MCP ImageContent block in addition to "
                "file path and metadata."
            )
        ),
    ] = False,
    include_base64: Annotated[
        bool,
        Field(description="Include base64-encoded image bytes in the JSON payload."),
    ] = False,
    include_text: Annotated[
        bool,
        Field(
            description=(
                "Read and include terminal pane text buffers via UI Automation in the JSON payload."
            )
        ),
    ] = True,
    wait_mode: Annotated[
        Literal["idle", "visual"],
        Field(
            description=(
                "Completion wait mode: 'idle' waits for child processes to exit and frame "
                "stability (default); 'visual' waits for visual frame stability without "
                "waiting for long-running child processes to exit."
            )
        ),
    ] = "idle",
) -> CallToolResult:
    """Spawn an isolated Windows Terminal, run commands via WM_CHAR, capture PNG, and close."""
    try:
        result = await asyncio.to_thread(
            _run_in_terminal_and_capture,
            commands=commands,
            profile=profile,
            workdir=workdir,
            cols=cols,
            rows=rows,
            split_pane=_split_cfg_from_schema(split_pane),
            env_prepend_path=env_prepend_path,
            timeout_seconds=timeout_seconds,
            settle_ms=settle_ms,
            output_path=output_path,
            pos=pos,
            format=format,
            include_base64=include_base64,
            include_text=include_text,
            wait_mode=wait_mode,
        )
        payload = result.to_dict(include_base64=include_base64)
        return _build_image_tool_result(
            payload,
            result.capture.output_path,
            include_image=include_image,
        )
    except Exception as exc:
        _raise_tool_error(exc)


@mcp.tool(
    name="terminal_open",
    title="Open Isolated Windows Terminal Session",
    annotations=ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=True,
    ),
)
async def terminal_open(
    profile: Annotated[
        str,
        Field(
            description=(
                "Windows Terminal profile name (e.g. 'Windows PowerShell', "
                "'PowerShell', 'Ubuntu', 'Command Prompt')."
            )
        ),
    ] = "Windows PowerShell",
    workdir: Annotated[
        Optional[str],
        Field(description="Starting working directory passed via wt.exe -d."),
    ] = None,
    cols: Annotated[
        int,
        Field(description="Terminal column width (20-400).", ge=20, le=400),
    ] = 120,
    rows: Annotated[
        int,
        Field(description="Terminal row height (5-150).", ge=5, le=150),
    ] = 30,
    split_pane: Annotated[
        Optional[SplitPaneSchema],
        Field(
            description=(
                "Optional split-pane configuration created immediately on open "
                "(e.g. horizontal/vertical server + client panes)."
            )
        ),
    ] = None,
    env_prepend_path: Annotated[
        Optional[Union[str, list[str]]],
        Field(
            description=(
                "Directory path (or list of paths) prepended to PATH safely without "
                "wt.exe ';' parsing conflicts."
            )
        ),
    ] = None,
    commands: Annotated[
        Union[str, list[str]],
        Field(description="Optional initial command(s) to run in the primary pane on open."),
    ] = (),
    pos: Annotated[
        Optional[str],
        Field(description="Optional window x,y position passed to wt.exe --pos (e.g. '20,20')."),
    ] = None,
    timeout_seconds: Annotated[
        float,
        Field(
            description="Maximum seconds to wait for window spawn and initial commands.",
            ge=2.0,
            le=300.0,
        ),
    ] = 30.0,
    settle_ms: Annotated[
        int,
        Field(description="Milliseconds of visual frame stability.", ge=100, le=10000),
    ] = 400,
    idle_ttl_seconds: Annotated[
        float,
        Field(
            description="Auto-close timeout in seconds if the session is left idle.",
            ge=10.0,
            le=3600.0,
        ),
    ] = DEFAULT_SESSION_TTL_SECONDS,
    wait_mode: Annotated[
        Literal["visual", "idle"],
        Field(
            description=(
                "Wait mode for initial commands: 'visual' settles without waiting for "
                "background processes to exit; 'idle' waits for child processes to exit."
            )
        ),
    ] = "visual",
    capture: Annotated[
        bool,
        Field(description="Capture an initial screenshot on open."),
    ] = False,
    output_path: Annotated[
        Optional[str],
        Field(description="Destination screenshot file path when capture is true."),
    ] = None,
    format: Annotated[
        Literal["png", "jpeg", "webp", "bmp"],
        Field(description="Output image format ('png', 'jpeg', 'webp', or 'bmp')."),
    ] = "png",
    include_image: Annotated[
        bool,
        Field(description="Attach the captured image when capture is true."),
    ] = False,
    include_base64: Annotated[
        bool,
        Field(description="Include base64-encoded image bytes when capture is true."),
    ] = False,
    include_text: Annotated[
        bool,
        Field(description="Read and include terminal pane text buffers in the JSON payload."),
    ] = False,
) -> CallToolResult:
    """Spawn a persistent isolated Windows Terminal session scoped to winshot."""
    try:
        result = await asyncio.to_thread(
            _open_terminal_session,
            profile=profile,
            workdir=workdir,
            cols=cols,
            rows=rows,
            split_pane=_split_cfg_from_schema(split_pane),
            env_prepend_path=env_prepend_path,
            commands=commands,
            pos=pos,
            timeout_seconds=timeout_seconds,
            settle_ms=settle_ms,
            idle_ttl_seconds=idle_ttl_seconds,
            wait_mode=wait_mode,
            capture=capture,
            include_text=include_text,
            output_path=output_path,
            format=format,
            include_base64=include_base64,
        )
        payload = result.to_dict(include_base64=include_base64)
        return _build_image_tool_result(
            payload,
            result.capture.output_path if result.capture is not None else None,
            include_image=include_image and result.capture is not None,
        )
    except Exception as exc:
        _raise_tool_error(exc)


@mcp.tool(
    name="terminal_send",
    title="Send Input to Isolated Terminal Session",
    annotations=ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=True,
    ),
)
async def terminal_send(
    session_id: Annotated[
        str,
        Field(description="Session ID returned by terminal_open."),
    ],
    text: Annotated[
        Optional[str],
        Field(description="Text or command(s) to type via WM_CHAR (supports multiline)."),
    ] = None,
    keys: Annotated[
        Optional[list[str]],
        Field(
            description=(
                "Optional sequence of special keys to send after text, e.g. "
                "'enter', 'tab', 'esc', 'backspace', 'ctrl+c', 'ctrl+d', 'ctrl+z', "
                "'ctrl+l', 'up', 'down', 'left', 'right', 'home', 'end', 'delete'."
            )
        ),
    ] = None,
    press_enter: Annotated[
        bool,
        Field(description="Press Enter after each line in 'text' (default true)."),
    ] = True,
    pane: Annotated[
        Optional[Literal["primary", "split"]],
        Field(
            description="Optional target pane to focus before sending input ('primary' or 'split')."
        ),
    ] = None,
    wait_mode: Annotated[
        Literal["visual", "idle", "none"],
        Field(
            description=(
                "Wait behavior after input: 'visual' waits for output frame stability "
                "(works with active servers/REPLs); 'idle' waits for child processes to exit; "
                "'none' returns without waiting."
            )
        ),
    ] = "visual",
    timeout_seconds: Annotated[
        float,
        Field(description="Maximum seconds to wait for output stabilization.", ge=0.5, le=300.0),
    ] = 15.0,
    settle_ms: Annotated[
        int,
        Field(description="Milliseconds of visual frame stability.", ge=100, le=10000),
    ] = 400,
    capture: Annotated[
        bool,
        Field(description="Capture a screenshot after sending input (default true)."),
    ] = True,
    output_path: Annotated[
        Optional[str],
        Field(description="Destination screenshot file path when capture is true."),
    ] = None,
    format: Annotated[
        Literal["png", "jpeg", "webp", "bmp"],
        Field(description="Output image format ('png', 'jpeg', 'webp', or 'bmp')."),
    ] = "png",
    include_image: Annotated[
        bool,
        Field(description="Attach the captured image as an MCP ImageContent block."),
    ] = False,
    include_base64: Annotated[
        bool,
        Field(description="Include base64-encoded image bytes in the JSON payload."),
    ] = False,
    include_text: Annotated[
        bool,
        Field(description="Read and include terminal pane text buffers in the JSON payload."),
    ] = True,
) -> CallToolResult:
    """Send text and/or control keys to an active winshot-managed terminal session."""
    try:
        result = await asyncio.to_thread(
            _send_terminal_input,
            session_id,
            text=text,
            keys=keys,
            press_enter=press_enter,
            pane=pane,
            wait_mode=wait_mode,
            timeout_seconds=timeout_seconds,
            settle_ms=settle_ms,
            capture=capture,
            include_text=include_text,
            output_path=output_path,
            format=format,
            include_base64=include_base64,
        )
        payload = result.to_dict(include_base64=include_base64)
        return _build_image_tool_result(
            payload,
            result.capture.output_path if result.capture is not None else None,
            include_image=include_image and result.capture is not None,
        )
    except Exception as exc:
        _raise_tool_error(exc)


@mcp.tool(
    name="terminal_capture",
    title="Capture Isolated Terminal Session",
    annotations=ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
async def terminal_capture(
    session_id: Annotated[
        str,
        Field(description="Session ID returned by terminal_open."),
    ],
    output_path: Annotated[
        Optional[str],
        Field(description="Destination screenshot file path."),
    ] = None,
    format: Annotated[
        Literal["png", "jpeg", "webp", "bmp"],
        Field(description="Output image format ('png', 'jpeg', 'webp', or 'bmp')."),
    ] = "png",
    include_image: Annotated[
        bool,
        Field(description="Attach the captured image as an MCP ImageContent block."),
    ] = False,
    include_base64: Annotated[
        bool,
        Field(description="Include base64-encoded image bytes in the JSON payload."),
    ] = False,
    include_text: Annotated[
        bool,
        Field(description="Read and include terminal pane text buffers in the JSON payload."),
    ] = True,
    settle_ms: Annotated[
        int,
        Field(
            description=(
                "Optional milliseconds to wait for visual frame stability before capture "
                "(0 = immediate)."
            ),
            ge=0,
            le=10000,
        ),
    ] = 0,
    timeout_seconds: Annotated[
        float,
        Field(description="Maximum seconds to wait when settle_ms > 0.", ge=0.5, le=120.0),
    ] = 10.0,
) -> CallToolResult:
    """Capture the current offscreen frame of a winshot-managed Windows Terminal session."""
    try:
        result = await asyncio.to_thread(
            _capture_terminal_session,
            session_id,
            output_path=output_path,
            format=format,
            include_base64=include_base64,
            include_text=include_text,
            settle_ms=settle_ms,
            timeout_seconds=timeout_seconds,
        )
        payload = result.to_dict(include_base64=include_base64)
        return _build_image_tool_result(
            payload,
            result.capture.output_path,
            include_image=include_image,
        )
    except Exception as exc:
        _raise_tool_error(exc)


@mcp.tool(
    name="terminal_read",
    title="Read Terminal Text Buffers",
    annotations=ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
async def terminal_read(
    session_id: Annotated[
        str,
        Field(description="Session ID returned by terminal_open."),
    ],
    pane: Annotated[
        Literal["primary", "split", "all"],
        Field(description="Which pane buffer to read: 'primary', 'split', or 'all'."),
    ] = "all",
    max_chars: Annotated[
        int,
        Field(description="Maximum characters to read per pane.", ge=100, le=100000),
    ] = 8000,
    tail_lines: Annotated[
        Optional[int],
        Field(
            description="Optional limit returning only the last N lines per pane.",
            ge=1,
            le=2000,
        ),
    ] = None,
) -> CallToolResult:
    """Read raw text buffers from an active winshot-managed terminal session via UIA."""
    try:
        result = await asyncio.to_thread(
            _read_terminal_session_text,
            session_id,
            pane=pane,
            max_chars=max_chars,
            tail_lines=tail_lines,
        )
        payload = result.to_dict()
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(payload, indent=2))],
            structured_content=payload,
        )
    except Exception as exc:
        _raise_tool_error(exc)


@mcp.tool(
    name="terminal_close",
    title="Close Isolated Terminal Session",
    annotations=ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def terminal_close(
    session_id: Annotated[
        str,
        Field(description="Session ID returned by terminal_open."),
    ],
    capture_final: Annotated[
        bool,
        Field(description="Capture one final screenshot right before closing the window."),
    ] = False,
    output_path: Annotated[
        Optional[str],
        Field(description="Destination screenshot file path when capture_final is true."),
    ] = None,
    format: Annotated[
        Literal["png", "jpeg", "webp", "bmp"],
        Field(description="Output image format ('png', 'jpeg', 'webp', or 'bmp')."),
    ] = "png",
    include_image: Annotated[
        bool,
        Field(description="Attach the final captured image when capture_final is true."),
    ] = False,
    include_base64: Annotated[
        bool,
        Field(description="Include base64-encoded image bytes when capture_final is true."),
    ] = False,
) -> CallToolResult:
    """Close an isolated winshot-managed Windows Terminal session cleanly."""
    try:
        result = await asyncio.to_thread(
            _close_terminal_session,
            session_id,
            capture_final=capture_final,
            output_path=output_path,
            format=format,
            include_base64=include_base64,
        )
        payload = result.to_dict(include_base64=include_base64)
        return _build_image_tool_result(
            payload,
            result.capture.output_path if result.capture is not None else None,
            include_image=include_image and result.capture is not None,
        )
    except Exception as exc:
        _raise_tool_error(exc)


def main(argv: list[str] | None = None) -> None:
    """Run the winshot-mcp stdio MCP server."""
    parser = argparse.ArgumentParser(
        prog="winshot-mcp",
        description=(
            "AI-ready Windows 11 isolated terminal automation & offscreen lab screenshot "
            "MCP server (stdio)."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.parse_args(argv)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
