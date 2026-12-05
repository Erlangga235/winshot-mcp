# winshot-mcp

Offscreen window and Windows Terminal screenshot server (MCP + CLI) for Windows 11.

Capture clean screenshots of desktop apps or run commands inside an isolated Windows Terminal session, without stealing mouse or keyboard focus, and without Windows 11 drop-shadow borders.

- **Works in the background:** Captures windows even when covered by other apps or when no window is focused.
- **Shadow-free, DPI-accurate output:** Trims Windows 11's invisible resize-shadow padding and respects per-monitor display scaling.
- **Isolated terminal sessions:** Opens a temporary Windows Terminal window (including split panes such as PowerShell + Ubuntu WSL), runs commands quietly, waits for output to finish rendering, saves the screenshot, and closes only what it opened.

## Quickstart

### Requirements

- Windows 11 or Windows 10 for live capture *(imports and mocked unit tests run on any OS)*
- Python 3.10+
- Windows Terminal for terminal command capture

### Option 1: Setup with an AI Agent

Paste this prompt into an AI coding agent (Antigravity, Claude Code, Cursor, or Codex) to check prerequisites, install dependencies, register the MCP server, and verify it on Windows:

```text
Set up the winshot-mcp server from https://github.com/Erlangga235/winshot-mcp.git on this Windows machine:
1. Check prerequisites:
   - Confirm Python 3.10+ and uv are installed (`uv --version`; if uv is missing, install it via `winget install --id astral-sh.uv -e` or ask me to install it).
   - Confirm Windows Terminal is available (`Get-Command wt.exe`); if missing, install `Microsoft.WindowsTerminal` via winget or note that only `list_windows` and `capture_window` will be usable until Windows Terminal is installed.
2. Clone the repo to a clean local directory (or use the current workspace if already cloned) and run `uv sync` to create `.venv` with `mcp`, `pillow`, and `pydantic`.
3. Verify the installation:
   - Run `uv run pytest -m "not integration" -v`
   - Run `uv run python -c "import asyncio; from winshot import server, list_windows; print('tools:', len(asyncio.run(server.mcp.list_tools())), 'windows:', len(list_windows()))"`
   - Confirm `uv run winshot --version` and `uv run winshot-mcp --version` exit 0.
4. Register `"winshot"` in my active MCP client config (`mcp_config.json`, `claude_desktop_config.json`, or `.cursor/mcp.json`) without removing existing servers:
   - `command`: `"uv"`
   - `args`: `["--directory", "<repo>", "run", "winshot-mcp"]`
5. Tell me to reload the MCP client, then confirm `list_windows` works.
```

### Option 2: Manual Setup

**Using uv (recommended):**

```powershell
git clone https://github.com/Erlangga235/winshot-mcp.git
cd winshot-mcp
uv sync
```

**Using pip + venv:**

```powershell
git clone https://github.com/Erlangga235/winshot-mcp.git
cd winshot-mcp
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
```

For development tools (`pytest` and `ruff`), install with `pip install -e ".[dev]"`. To install without cloning, run `pip install git+https://github.com/Erlangga235/winshot-mcp.git`.

**Add to your MCP client** (`mcp_config.json`, `claude_desktop_config.json`, or `.cursor/mcp.json`):

If installed with uv:

```json
{
  "mcpServers": {
    "winshot": {
      "command": "uv",
      "args": ["--directory", "C:\\path\\to\\winshot-mcp", "run", "winshot-mcp"]
    }
  }
}
```

If installed in a virtual environment with pip:

```json
{
  "mcpServers": {
    "winshot": {
      "command": "C:\\path\\to\\winshot-mcp\\.venv\\Scripts\\winshot-mcp.exe"
    }
  }
}
```

*(If installed globally or via `uv tool install`, use `"command": "winshot-mcp"`.)*

## MCP Tools

| Tool | Description |
| --- | --- |
| `list_windows` | List visible desktop windows with handle, title, process, and dimensions. |
| `capture_window` | Capture any matching window offscreen and save it as PNG, JPEG, WebP, or BMP. |
| `run_in_terminal_and_capture` | Spawn an isolated Windows Terminal, run commands, wait until settled, capture, and close. |

<details>
<summary>Parameter reference</summary>

### `list_windows`

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `filter_class` | string \| null | null | Case-insensitive substring filter on window class name |
| `filter_title` | string \| null | null | Case-insensitive substring filter on window title |
| `visible_only` | boolean | true | Skip hidden and cloaked windows |
| `include_cloaked` | boolean | false | Include DWM-cloaked UWP and virtual-desktop windows |

### `capture_window`

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `hwnd` | integer \| null | null | Target window handle |
| `title_pattern` | string \| null | null | Case-insensitive regex matched against window title |
| `process_name` | string \| null | null | Target executable name (for example, notepad or WindowsTerminal.exe) |
| `output_path` | string \| null | null | Destination file path (defaults to the system temp winshot folder) |
| `crop_shadow` | boolean | true | Trim Windows 11 invisible resize-shadow margins |
| `format` | string | png | Output format: png, jpeg, webp, or bmp |
| `restore_minimized` | boolean | true | Restore minimized windows before capture and attach a warning |
| `include_image` | boolean | false | Attach an MCP image block to the response |
| `include_base64` | boolean | false | Include base64 image data in the JSON response |

### `run_in_terminal_and_capture`

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `commands` | string \| string[] | required | Command string (multiline supported) or list of commands |
| `profile` | string | Windows PowerShell | Primary Windows Terminal profile |
| `workdir` | string \| null | null | Starting working directory |
| `cols` / `rows` | integer | 120 / 30 | Terminal grid size |
| `split_pane` | object \| null | null | Optional second pane: direction (horizontal/vertical), profile, commands, ratio, workdir |
| `env_prepend_path` | string \| string[] \| null | null | Directory paths prepended to PATH safely |
| `timeout_seconds` | number | 30.0 | Maximum wait time for spawn, execution, and rendering |
| `settle_ms` | integer | 400 | Frame-stability hold duration after child processes finish |
| `output_path` | string \| null | null | Destination file path (defaults to the system temp winshot folder) |
| `pos` | string \| null | null | Optional window x,y position |
| `format` | string | png | Output format: png, jpeg, webp, or bmp |
| `include_image` / `include_base64` | boolean | false | Attach an MCP image block or base64 payload |

</details>

## CLI Usage

Both `winshot` and `wincap` provide the same command-line interface:

```powershell
# List visible windows
winshot list --title PowerShell

# Capture an app offscreen
winshot capture --process notepad --output .\notepad.png

# Run commands in an isolated PowerShell + Ubuntu split pane and capture
winshot run --cols 134 --rows 30 `
  --split-dir horizontal --split-profile Ubuntu --split-ratio 0.35 `
  --split-cmd "uname -a" `
  --output .\split.png -- "Get-Date" "Get-Location"
```

## How It Works

Winshot uses pure `ctypes` Win32 bindings and Pillow with no external GUI automation frameworks:

1. **Offscreen capture:** Enables per-monitor DPI awareness, renders the target window surface via `PrintWindow` (`PW_RENDERFULLCONTENT`) into a memory bitmap, and crops the result to `DWMWA_EXTENDED_FRAME_BOUNDS` to strip invisible Windows 11 shadow borders.
2. **Unfocused terminal control:** Launches an isolated named Windows Terminal session, passes PowerShell startup paths as UTF-16LE base64 (`-EncodedCommand`) to avoid delimiter conflicts, and sends keystrokes directly to the XAML input host via `WM_CHAR`.
3. **Deterministic waiting:** Polls active child processes alongside cursor-blink-tolerant frame differences until output settles, then closes only the spawned window handle.

### Notes & Limitations

| Topic | Behavior |
| --- | --- |
| Platform support | Live capture requires Windows 10 or 11. On Linux and macOS, imports and mocked tests work normally, while live Win32 calls raise `PlatformNotSupportedError`. |
| Protected or GPU surfaces | DRM video and exclusive fullscreen DirectX/Vulkan overlays may render as solid black; blank captures include a warning in the metadata. |
| Minimized windows | Minimized windows cannot paint offscreen content. By default they are restored before capture with a warning; pass `restore_minimized=False` or `--no-restore` to fail instead. |
| Shared terminal process | Windows Terminal hosts multiple windows inside a single process. Only the spawned window handle is closed on exit, leaving your existing terminal windows open. |
| Sandboxed desktops | Inside isolated non-default Win32 desktops (such as sandboxed CI runners), standard Win32 capture works normally, while store-packaged Windows Terminal spawns on the interactive desktop. |

## Development

```powershell
# Unit tests (mocked Win32 backend)
uv run pytest -m "not integration" -v

# Live Windows & Windows Terminal smoke tests
uv run pytest -m integration -v

# Lint
uv run ruff check src tests
```

## License

MIT (see [LICENSE](LICENSE)).
