"""stdio MCP Server (`winshot-mcp`) exposing Windows 11 offscreen window & terminal capture."""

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
from .terminal import SplitPaneConfig
from .terminal import run_in_terminal_and_capture as _run_in_terminal_and_capture

mcp = MCPServer(
    "winshot_mcp",
    instructions=(
        "Windows 11 offscreen window and Windows Terminal screenshot MCP server. "
        "Use list_windows to discover desktop HWNDs and DWM extended bounds, "
        "capture_window to capture any Win32/WinUI window offscreen without foreground focus, "
        "and run_in_terminal_and_capture to run commands interactively in an isolated "
        "Windows Terminal window (with optional split-pane), wait deterministically for "
        "completion, capture a shadow-cropped screenshot, and close only the spawned window."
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
    output_path: str,
    *,
    include_image: bool,
) -> CallToolResult:
    content: list[TextContent | ImageContent] = [
        TextContent(type="text", text=json.dumps(payload, indent=2))
    ]
    if include_image:
        content.append(Image(path=output_path).to_image_content())
    return CallToolResult(content=content, structured_content=payload)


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
) -> CallToolResult:
    """Spawn an isolated Windows Terminal, run commands via WM_CHAR, capture PNG, and close."""
    try:
        split_cfg = (
            SplitPaneConfig(
                direction=split_pane.direction,
                profile=split_pane.profile,
                commands=split_pane.commands,
                ratio=split_pane.ratio,
                workdir=split_pane.workdir,
            )
            if split_pane is not None
            else None
        )
        result = await asyncio.to_thread(
            _run_in_terminal_and_capture,
            commands=commands,
            profile=profile,
            workdir=workdir,
            cols=cols,
            rows=rows,
            split_pane=split_cfg,
            env_prepend_path=env_prepend_path,
            timeout_seconds=timeout_seconds,
            settle_ms=settle_ms,
            output_path=output_path,
            pos=pos,
            format=format,
            include_base64=include_base64,
        )
        payload = result.to_dict(include_base64=include_base64)
        return _build_image_tool_result(
            payload,
            result.capture.output_path,
            include_image=include_image,
        )
    except Exception as exc:
        _raise_tool_error(exc)


def main(argv: list[str] | None = None) -> None:
    """Run the winshot-mcp stdio MCP server."""
    parser = argparse.ArgumentParser(
        prog="winshot-mcp",
        description="Windows 11 offscreen window & Windows Terminal screenshot MCP server (stdio).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.parse_args(argv)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
