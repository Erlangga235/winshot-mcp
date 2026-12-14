# winshot-mcp

**AI Terminal Lab & Assignment Automation MCP for Windows 11**

[![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D4?style=flat&logo=windows&logoColor=white)](#requirements)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat&logo=python&logoColor=white)](#requirements)
[![MCP Server](https://img.shields.io/badge/MCP-Server-6E56CF?style=flat)](#mcp-tools)
[![License](https://img.shields.io/badge/License-MIT-2EA44F?style=flat)](LICENSE)

Let your AI coding agent **run interactive terminal labs, drive client-server demos across split panes, test WSL/Linux environments, and capture crisp, shadow-free screenshots for lab reports**—completely hands-free and without stealing your mouse or keyboard focus.

---

## Visual Showcase

### 1. Live Client-Server Split-Pane Demo (`terminal_open` → `terminal_send` → `terminal_capture`)

![Live TCP Server and Client Split-Pane Demo](docs/assets/demo_split_client_server.png)

### 2. Windows PowerShell + Ubuntu WSL Dual-Pane Lab (`run_in_terminal_and_capture`)

![Windows PowerShell and Ubuntu WSL Split-Pane Lab](docs/assets/demo_ps_wsl_lab.png)

---

## How Interactive Terminal Sessions Work

```mermaid
sequenceDiagram
    participant AI as AI Agent
    participant MCP as winshot-mcp
    participant WT as Isolated Windows Terminal

    AI->>MCP: terminal_open(split_pane=vertical)
    MCP->>WT: Spawn wt.exe -w winshot_sess_... + split-pane
    MCP-->>AI: session_id (active_pane="primary")

    AI->>MCP: terminal_send(session_id, text="python server.py", pane="primary", wait_mode="visual")
    MCP->>WT: Send WM_CHAR + wait for visual settle (server stays alive)
    MCP-->>AI: settled=true, active_processes=true

    AI->>MCP: terminal_send(session_id, text="python client.py", pane="split")
    MCP->>WT: wt.exe move-focus right + WM_CHAR + capture PNG
    MCP-->>AI: screenshot path + ImageContent

    AI->>MCP: terminal_close(session_id)
    MCP->>WT: Close only spawned HWND
```

---

## Real-World CS & IT Lab Workflows

Copy-paste these prompts directly into your AI coding assistant (Antigravity, Claude Code, Cursor, or Codex) once `winshot` is connected:

### 1. Live Client-Server Split-Pane Demo *(Socket / Networking / Distributed Systems)*
> *"Open an isolated vertical split-pane terminal with `winshot`. Run `python server.py` in the primary pane with `wait_mode="visual"`, then switch to the split pane, run `python client.py`, send 2 test messages, capture a clean PNG for my lab report, and close the session."*

### 2. Windows PowerShell + Ubuntu WSL Dual-Environment Lab *(OS / Linux / Security)*
> *"Use `winshot` (`run_in_terminal_and_capture`) with a horizontal split pane: run `ipconfig` / Python checks in Windows PowerShell on top, and `uname -sr && ip -brief addr && ss -tulpn` in Ubuntu WSL on the bottom, then save the screenshot to `.\screenshots\lab_check.png`."*

### 3. Interactive CLI / REPL / Grading Verification *(C / Python / Database / Shell Labs)*
> *"Open a `winshot` terminal session in my project folder, run my interactive CLI quiz/REPL, type each test input step-by-step with `terminal_send`, send `ctrl+c` when finished, capture the final screen, and close the terminal."*

---

## Quickstart

### Requirements

- **OS:** Windows 11 or Windows 10 for live capture *(imports and mocked unit tests run on any OS)*
- **Python:** 3.10+
- **Terminal:** Windows Terminal (`wt.exe`) for terminal automation

### Option 1: Zero-Clone Setup with `uvx` (Recommended)

Add this directly to your MCP client config (`mcp_config.json`, `claude_desktop_config.json`, or `.cursor/mcp.json`) once published to PyPI:

```json
{
  "mcpServers": {
    "winshot": {
      "command": "uvx",
      "args": ["winshot-mcp"]
    }
  }
}
```

Or install directly from GitHub via `uvx`:

```json
{
  "mcpServers": {
    "winshot": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/Erlangga235/winshot-mcp.git", "winshot-mcp"]
    }
  }
}
```

### Option 2: Setup with an AI Agent

Paste this prompt into Antigravity, Claude Code, Cursor, or Codex to check prerequisites, install dependencies, register the MCP server, and verify it on Windows:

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

### Option 3: Manual Local Clone Setup

**Using `uv` (recommended):**

```powershell
git clone https://github.com/Erlangga235/winshot-mcp.git
cd winshot-mcp
uv sync
```

**Using `pip` + `venv`:**

```powershell
git clone https://github.com/Erlangga235/winshot-mcp.git
cd winshot-mcp
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
```

For development tools (`pytest` and `ruff`), install with `pip install -e ".[dev]"`. To install without cloning, run `pip install git+https://github.com/Erlangga235/winshot-mcp.git`.

**Register in your MCP client** (`mcp_config.json`, `claude_desktop_config.json`, or `.cursor/mcp.json`):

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

Or using the `.venv` executable directly:

```json
{
  "mcpServers": {
    "winshot": {
      "command": "C:\\path\\to\\winshot-mcp\\.venv\\Scripts\\winshot-mcp.exe"
    }
  }
}
```

---

## MCP Tools

| Tool | Use Case | Description |
| --- | --- | --- |
| `terminal_open` | Interactive sessions | Open an isolated Windows Terminal session (with optional `split_pane`) and return `session_id`. |
| `terminal_send` | Auto-input & keys | Type `text`, send special `keys` (`ctrl+c`, `ctrl+d`, `enter`, `tab`, arrows), switch `pane`, read text, and capture. |
| `terminal_read` | Text readback | Read raw terminal pane text buffers (`primary`, `split`, or `all`) offscreen via Windows UI Automation. |
| `terminal_capture` | Mid-run snapshots | Capture the current frame and text of an open `session_id` offscreen without closing it. |
| `terminal_close` | Cleanup | Close only the spawned `session_id` window (optionally capturing a final image). |
| `run_in_terminal_and_capture` | One-shot runs | Spawn an isolated terminal (with optional `split_pane`), run commands, wait, return text + PNG, and close. |
| `list_windows` | Window discovery | List visible desktop windows with `hwnd`, title, process, PID, and DWM bounds. |
| `capture_window` | GUI app capture | Capture any desktop window (Wireshark, Packet Tracer, browser, editor) offscreen with shadow crop. |

<details>
<summary>Parameter reference for all MCP tools</summary>

### `terminal_open`

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `profile` | string | Windows PowerShell | Primary Windows Terminal profile |
| `workdir` | string \| null | null | Starting working directory (`wt.exe -d`) |
| `cols` / `rows` | integer | 120 / 30 | Terminal grid size |
| `split_pane` | object \| null | null | Split pane created up front: `direction` (`horizontal`/`vertical`), `profile`, `commands`, `ratio`, `workdir` |
| `env_prepend_path` | string \| string[] \| null | null | Directory paths prepended to `PATH` safely |
| `commands` | string \| string[] | `[]` | Optional initial command(s) to run in the primary pane |
| `pos` | string \| null | null | Optional window `x,y` position |
| `timeout_seconds` | number | 30.0 | Maximum wait time for spawn and initial commands |
| `settle_ms` | integer | 400 | Visual stability hold duration in milliseconds |
| `idle_ttl_seconds` | number | 600.0 | Auto-close timeout if the session is left idle |
| `wait_mode` | string | visual | `visual` settles by frame stability; `idle` waits for child processes to exit |
| `capture` | boolean | false | Capture an initial screenshot on open |
| `output_path` / `format` | string \| null / string | null / png | Output path and format (`png`, `jpeg`, `webp`, `bmp`) when `capture` is true |
| `include_image` / `include_base64` | boolean | false | Attach an MCP image block or base64 payload when `capture` is true |
| `include_text` | boolean | false | Read and include terminal pane text buffers via UIA in JSON output |

### `terminal_send`

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `session_id` | string | required | Session ID returned by `terminal_open` |
| `text` | string \| null | null | Text or command(s) to type via `WM_CHAR` (multiline supported) |
| `keys` | string[] \| null | null | Special keys after `text`: `enter`, `tab`, `esc`, `backspace`, `space`, `ctrl+<a-z>`, `up`, `down`, `left`, `right`, `home`, `end`, `delete`, `page_up`, `page_down` |
| `press_enter` | boolean | true | Press Enter after each line in `text` |
| `pane` | string \| null | null | Target pane to focus before sending (`primary` or `split`) |
| `wait_mode` | string | visual | `visual` (settle frame without waiting for background processes), `idle` (wait for child exit), or `none` |
| `timeout_seconds` / `settle_ms` | number / integer | 15.0 / 400 | Wait timeout and frame stability threshold |
| `capture` | boolean | true | Capture a screenshot after sending input |
| `include_text` | boolean | true | Read and include terminal pane text buffers (`text` + `panes`) in JSON output |
| `output_path` / `format` | string \| null / string | null / png | Output path and format (`png`, `jpeg`, `webp`, `bmp`) |
| `include_image` / `include_base64` | boolean | false | Attach an MCP image block or base64 payload |

### `terminal_read`

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `session_id` | string | required | Session ID returned by `terminal_open` |
| `pane` | string | all | Which pane buffer to read: `primary`, `split`, or `all` |
| `max_chars` | integer | 8000 | Maximum characters to read per pane |
| `tail_lines` | integer \| null | null | Optional limit returning only the last N lines per pane |

### `terminal_capture`

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `session_id` | string | required | Session ID returned by `terminal_open` |
| `output_path` / `format` | string \| null / string | null / png | Destination image path and format (`png`, `jpeg`, `webp`, `bmp`) |
| `settle_ms` / `timeout_seconds` | integer / number | 0 / 10.0 | Optional visual settle hold before capture (`0` = immediate) |
| `include_text` | boolean | true | Read and include terminal pane text buffers (`text` + `panes`) in JSON output |
| `include_image` / `include_base64` | boolean | false | Attach an MCP image block or base64 payload |

### `terminal_close`

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `session_id` | string | required | Session ID returned by `terminal_open` |
| `capture_final` | boolean | false | Capture one final screenshot before closing |
| `output_path` / `format` | string \| null / string | null / png | Output path and format when `capture_final` is true |
| `include_image` / `include_base64` | boolean | false | Attach an MCP image block or base64 payload |

### `run_in_terminal_and_capture`

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `commands` | string \| string[] | required | Command string (multiline supported) or list of commands |
| `profile` | string | Windows PowerShell | Primary Windows Terminal profile |
| `workdir` | string \| null | null | Starting working directory |
| `cols` / `rows` | integer | 120 / 30 | Terminal grid size |
| `split_pane` | object \| null | null | Optional second pane: `direction` (`horizontal`/`vertical`), `profile`, `commands`, `ratio`, `workdir` |
| `env_prepend_path` | string \| string[] \| null | null | Directory paths prepended to `PATH` safely |
| `timeout_seconds` | number | 30.0 | Maximum wait time for spawn, execution, and rendering |
| `settle_ms` | integer | 400 | Frame-stability hold duration |
| `wait_mode` | string | idle | `idle` waits for child processes to exit; `visual` settles by frame stability |
| `output_path` / `pos` / `format` | string \| null / string | null / png | Destination path, window `x,y` position, and image format |
| `include_text` | boolean | true | Read and include terminal pane text buffers via UIA in JSON output |
| `include_image` / `include_base64` | boolean | false | Attach an MCP image block or base64 payload |

### `list_windows`

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `filter_class` | string \| null | null | Case-insensitive substring filter on Win32 class name |
| `filter_title` | string \| null | null | Case-insensitive substring filter on window title |
| `visible_only` | boolean | true | Skip hidden and cloaked windows |
| `include_cloaked` | boolean | false | Include DWM-cloaked UWP and virtual-desktop windows |

### `capture_window`

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `hwnd` | integer \| null | null | Target window handle |
| `title_pattern` | string \| null | null | Case-insensitive regex matched against window title |
| `process_name` | string \| null | null | Target executable name (e.g., `Wireshark`, `notepad`, `WindowsTerminal.exe`) |
| `output_path` | string \| null | null | Destination file path (defaults to temp `winshot` folder) |
| `crop_shadow` | boolean | true | Trim Windows 11 invisible resize-shadow margins |
| `format` | string | png | Output format: `png`, `jpeg`, `webp`, or `bmp` |
| `restore_minimized` | boolean | true | Restore minimized windows before capture and attach a warning |
| `include_image` / `include_base64` | boolean | false | Attach an MCP image block or base64 payload |

</details>

---

## CLI Usage

Both `winshot` and `wincap` expose the same command-line interface:

```powershell
# List visible windows
winshot list --title Wireshark

# Capture a GUI lab app offscreen
winshot capture --process Wireshark --output .\capture.png

# Run commands in an isolated PowerShell + Ubuntu split pane and capture
winshot run --cols 120 --rows 28 `
  --split-dir horizontal --split-profile Ubuntu --split-ratio 0.48 `
  --split-cmd "uname -a" `
  --output .\split.png -- "Get-Date" "Get-Location"
```

---

## How It Works & Limitations

`winshot-mcp` uses pure `ctypes` Win32 bindings and Pillow with no external GUI automation frameworks:

1. **Offscreen capture:** Enables per-monitor DPI awareness, renders the target window surface via `PrintWindow` (`PW_RENDERFULLCONTENT`) into a memory bitmap, and crops to `DWMWA_EXTENDED_FRAME_BOUNDS` to strip invisible Windows 11 shadow borders.
2. **Unfocused terminal control:** Launches an isolated named Windows Terminal session, passes PowerShell startup paths as UTF-16LE base64 (`-EncodedCommand`) to avoid `wt.exe` `;` delimiter conflicts, switches panes via `wt.exe move-focus`, and sends text/control keys directly to the XAML `InputSite` host via `WM_CHAR` and `WM_KEYDOWN`/`WM_KEYUP`.
3. **Offscreen text readback:** Reads clean text buffers from each `TermControl` pane via native `ctypes` Windows UI Automation (`IUIAutomationTextPattern`), without stealing focus or touching the clipboard.
4. **Deterministic waiting:** Polls active child processes (excluding console/WSL2 session host infrastructure like `conhost.exe`, `openconsole.exe`, `wslhost.exe`, `wslrelay.exe`) alongside cursor-blink-tolerant frame diffs until output settles, then closes only the spawned window handle.

| Topic | Behavior |
| --- | --- |
| Platform support | Live capture requires Windows 10 or 11. On Linux and macOS, imports and mocked tests work normally, while live Win32 calls raise `PlatformNotSupportedError`. |
| Protected or GPU surfaces | DRM video and exclusive fullscreen DirectX/Vulkan overlays may render as solid black; blank captures include a warning in metadata. |
| Minimized windows | Minimized windows cannot paint offscreen content. By default they are restored before capture with a warning; pass `restore_minimized=False` or `--no-restore` to fail instead. |
| Shared terminal process | Windows Terminal hosts multiple windows inside a single process. Only the spawned window handle is closed on exit, leaving your existing terminal windows open. |
| Sandboxed desktops | Inside isolated non-default Win32 desktops (such as sandboxed CI runners), standard Win32 capture works normally, while store-packaged Windows Terminal spawns on the interactive desktop. |

---

## Development

```powershell
# Unit tests (mocked Win32 backend)
uv run pytest -m "not integration" -v

# Live Windows & Windows Terminal smoke tests
uv run pytest -m integration -v

# Lint
uv run ruff check src tests
```

---

## License

MIT (see [LICENSE](LICENSE)).
