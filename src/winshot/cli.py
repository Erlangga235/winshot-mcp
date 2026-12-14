"""Command-line interface (`winshot` / `wincap`) for terminal lab automation & offscreen capture."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from . import __version__
from ._win32 import Win32Error
from .capture import capture_window, list_windows
from .terminal import SplitPaneConfig, run_in_terminal_and_capture


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="winshot",
        description=(
            "Windows 11 isolated terminal lab automation and offscreen window screenshot CLI."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    # list
    p_list = sub.add_parser("list", help="List top-level desktop windows.")
    p_list.add_argument("--class", dest="filter_class", help="Filter by Win32 class substring.")
    p_list.add_argument("--title", dest="filter_title", help="Filter by window title substring.")
    p_list.add_argument(
        "--all",
        dest="include_hidden",
        action="store_true",
        help="Include invisible and DWM-cloaked windows.",
    )
    p_list.add_argument("--json", dest="as_json", action="store_true", help="Print JSON output.")

    # capture
    p_cap = sub.add_parser("capture", help="Capture a matching window offscreen via PrintWindow.")
    p_cap.add_argument("--hwnd", type=int, help="Target window HWND.")
    p_cap.add_argument("--title", dest="title_pattern", help="Case-insensitive regex on title.")
    p_cap.add_argument("--process", dest="process_name", help="Target process name (e.g. notepad).")
    p_cap.add_argument("-o", "--output", dest="output_path", help="Output image path.")
    p_cap.add_argument(
        "--no-crop-shadow",
        action="store_true",
        help="Keep Windows 11 DWM invisible resize-shadow border.",
    )
    p_cap.add_argument(
        "--format",
        default="png",
        choices=["png", "jpeg", "jpg", "webp", "bmp"],
        help="Image format (default: png).",
    )
    p_cap.add_argument(
        "--no-restore",
        action="store_true",
        help="Fail instead of restoring minimized (IsIconic) windows.",
    )
    p_cap.add_argument("--base64", action="store_true", help="Include base64 bytes in JSON output.")
    p_cap.add_argument("--json", dest="as_json", action="store_true", help="Print JSON output.")

    # run
    p_run = sub.add_parser(
        "run",
        help=(
            "Spawn an isolated Windows Terminal, run commands, wait deterministically, "
            "capture, and close."
        ),
    )
    p_run.add_argument(
        "-p",
        "--profile",
        default="Windows PowerShell",
        help="Windows Terminal profile (default: 'Windows PowerShell').",
    )
    p_run.add_argument("-d", "--workdir", help="Starting working directory.")
    p_run.add_argument("--cols", type=int, default=120, help="Terminal columns (default: 120).")
    p_run.add_argument("--rows", type=int, default=30, help="Terminal rows (default: 30).")
    p_run.add_argument("--pos", help="Optional window x,y position (e.g. '20,20').")
    p_run.add_argument(
        "--prepend-path",
        action="append",
        dest="env_prepend_path",
        help="Directory to prepend to PATH (repeatable).",
    )
    p_run.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="Max seconds to wait for completion & settle (default: 30).",
    )
    p_run.add_argument(
        "--settle-ms",
        type=int,
        default=400,
        help="Frame stability hold time in ms (default: 400).",
    )
    p_run.add_argument("-o", "--output", dest="output_path", help="Output image path.")
    p_run.add_argument(
        "--format",
        default="png",
        choices=["png", "jpeg", "jpg", "webp", "bmp"],
        help="Image format (default: png).",
    )
    p_run.add_argument(
        "--split-dir",
        choices=["horizontal", "vertical"],
        help="Optional split-pane direction.",
    )
    p_run.add_argument("--split-profile", help="Profile for the second split pane.")
    p_run.add_argument(
        "--split-cmd",
        action="append",
        dest="split_cmds",
        help="Command to run in the second split pane (repeatable).",
    )
    p_run.add_argument(
        "--split-ratio",
        type=float,
        default=0.5,
        help="Size fraction for the second split pane (default: 0.5).",
    )
    p_run.add_argument("--split-workdir", help="Working directory for the second split pane.")
    p_run.add_argument("--base64", action="store_true", help="Include base64 bytes in JSON output.")
    p_run.add_argument("--json", dest="as_json", action="store_true", help="Print JSON output.")
    p_run.add_argument(
        "commands",
        nargs="+",
        help="Commands to execute interactively in the primary pane.",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.subcommand == "list":
            windows = list_windows(
                filter_class=args.filter_class,
                filter_title=args.filter_title,
                visible_only=not args.include_hidden,
                include_cloaked=args.include_hidden,
            )
            if args.as_json:
                print(
                    json.dumps(
                        {"count": len(windows), "windows": [w.to_dict() for w in windows]}, indent=2
                    )
                )
            else:
                if not windows:
                    print("No matching windows found.")
                for w in windows:
                    min_tag = " [MINIMIZED]" if w.is_minimized else ""
                    print(
                        f"HWND={w.hwnd:<10} PID={w.pid:<7} {w.width}x{w.height:<10} "
                        f"{w.process_name or '?':<22} [{w.class_name}] {w.title!r}{min_tag}"
                    )
            return 0

        if args.subcommand == "capture":
            res = capture_window(
                hwnd=args.hwnd,
                title_pattern=args.title_pattern,
                process_name=args.process_name,
                output_path=args.output_path,
                crop_shadow=not args.no_crop_shadow,
                format=args.format,
                restore_minimized=not args.no_restore,
                include_base64=args.base64,
            )
            if args.as_json:
                print(json.dumps(res.to_dict(include_base64=args.base64), indent=2))
            else:
                print(f"Saved {res.output_path} ({res.width}x{res.height}, {res.format})")
                for warn in res.warnings:
                    print(f"Warning: {warn}", file=sys.stderr)
            return 0

        if args.subcommand == "run":
            split_cfg = None
            if args.split_dir or args.split_profile or args.split_cmds:
                split_cfg = SplitPaneConfig(
                    direction=args.split_dir or "horizontal",
                    profile=args.split_profile,
                    commands=args.split_cmds or [],
                    ratio=args.split_ratio,
                    workdir=args.split_workdir,
                )
            res = run_in_terminal_and_capture(
                commands=args.commands,
                profile=args.profile,
                workdir=args.workdir,
                cols=args.cols,
                rows=args.rows,
                split_pane=split_cfg,
                env_prepend_path=args.env_prepend_path,
                timeout_seconds=args.timeout,
                settle_ms=args.settle_ms,
                output_path=args.output_path,
                pos=args.pos,
                format=args.format,
                include_base64=args.base64,
            )
            if args.as_json:
                print(json.dumps(res.to_dict(include_base64=args.base64), indent=2))
            else:
                print(
                    f"Saved {res.capture.output_path} ({res.capture.width}x{res.capture.height}, "
                    f"settled={res.settled}, {res.elapsed_seconds:.2f}s)"
                )
                for warn in res.capture.warnings:
                    print(f"Warning: {warn}", file=sys.stderr)
            return 0

    except (Win32Error, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
