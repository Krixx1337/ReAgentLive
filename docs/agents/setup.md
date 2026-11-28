# Set up ReAgentLive

Instructions an AI agent follows to install ReAgentLive for a workspace.

## 1. Establish the inputs

Right now (preview), use a clone of this repository and its prebuilt binaries
in `bin/`. When a matched release ZIP bundle (containing `release.json`,
`wheels/` and `bin/`) is available later, use the release-bundle path in
section 2b instead.

Use the user's chosen workspace, agent profile, MCP client and DLL loader. A
workspace can be an existing project or a new folder for target notes and
scripts; it does not need to build a mod. Do not request private source or C++
tools. Choose `core` (default) for a generic Windows x64 target
(`bin/reagentlive-core.dll`, prefix `reagentlive`, Lua/memory/native-object
inspection and code helper) or `unreal` for an Unreal Engine target
(`bin/reagentlive-unreal.dll`, prefix `reagentlive-ue`, core plus Unreal
modules). Choose `manual` when the client is not one of the supported MCP file
formats (`claude-code` / `copilot` use `.mcp.json`, `cursor` uses
`.cursor/mcp.json`). Read existing workspace instructions before choosing
approval. Default to `read-only` (`--read-only`); omit `--read-only` only
when the user has authorized writes (`auto` or `bypass`).

## 2a. Install from a preview checkout (using `bin/`)

Create the workspace if it does not exist, create a dedicated Windows x64
Python 3.11+ virtual environment, and install the checkout with MCP
dependencies:

```powershell
New-Item -ItemType Directory -Force C:\reversing\my-target | Out-Null
python -m venv C:\reversing\my-target\.reagentlive\venv
C:\reversing\my-target\.reagentlive\venv\Scripts\python.exe -m pip install "C:\reagentlive[mcp]"
```

Verify the prebuilt binaries in `C:\reagentlive\bin\` against
`C:\reagentlive\bin\SHA256SUMS.txt` (`Get-FileHash -Algorithm SHA256`), then
register the MCP server in the workspace's client config (`.mcp.json` for
Claude Code/Copilot, `.cursor/mcp.json` for Cursor, or report it for `manual`)
while preserving all unrelated MCP entries and user files:

```json
{
  "mcpServers": {
    "reagentlive": {
      "type": "stdio",
      "command": "C:\\reversing\\my-target\\.reagentlive\\venv\\Scripts\\python.exe",
      "args": [
        "-I", "-m", "reagentlive", "mcp",
        "--prefix", "reagentlive",
        "--project", "C:\\reversing\\my-target",
        "--read-only"
      ],
      "env": {
        "REAGENTLIVE_CODE": "C:\\reagentlive\\bin\\reagentlive-code.exe"
      }
    }
  }
}
```

Use `"reagentlive-ue"` for `--prefix` when selecting the `unreal` profile
(`bin/reagentlive-unreal.dll`). Add `.reagentlive/` to `.gitignore` if needed,
and point workspace `AGENTS.md` at `C:\reagentlive\.claude\skills\reagentlive\SKILL.md`
without replacing user instructions or a user-owned skill.
Use a trusted workspace: activating its MCP server intentionally loads project
Python commands from `verbs.py`.

## 2b. Install from a release ZIP bundle (when available)

When using an extracted release bundle (which includes `release.json`,
`wheels/` and `bin/`), run its script from PowerShell with absolute paths:

```powershell
New-Item -ItemType Directory -Force C:\reversing\my-target | Out-Null
powershell -NoProfile -ExecutionPolicy Bypass -File C:\reagentlive\release\setup.ps1 -Project C:\reversing\my-target -Profile core -Client claude-code
```

Supported `-Client` values are `claude-code`, `cursor`, `copilot` and `manual`.
Optional arguments: `-Profile core|unreal` (default `core`),
`-Loader C:\tools\loader.exe`, `-Approval read-only|auto|bypass`, and
`-Python C:\Python\python.exe`. `setup.ps1` verifies `release.json` hashes,
creates a dedicated environment under `.reagentlive/venvs/`, installs the wheel,
runs runtime/helper checks, and writes `reagentlive.json` and MCP config while
preserving unrelated entries and user files. Follow any emitted
`manual_cleanup` step when switching clients.

## 3. Check the installation

For a preview checkout, verify the installed client and helper handshake
(no target DLL needed):

```powershell
$env:REAGENTLIVE_CODE = 'C:\reagentlive\bin\reagentlive-code.exe'
C:\reversing\my-target\.reagentlive\venv\Scripts\python.exe -I -m reagentlive --help
```

For an extracted release bundle, run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\reagentlive\release\setup.ps1 -Action Check -Project C:\reversing\my-target
```

Check verifies release hashes, workspace configuration, installed package
version, Lua resources, MCP import and the code helper handshake. A failure
returns `ok:false` and a reason; fix that reason rather than bypassing a check.
Rerunning setup is supported.

## 4. Connect to the target

Have the user start their offline target and load the chosen DLL
(`bin/reagentlive-core.dll` for `core`, or `bin/reagentlive-unreal.dll` for
`unreal`) using their DLL loader. Reload the MCP configuration in the client if
needed, then verify the read-only connection:

```powershell
# Preview checkout (use --prefix reagentlive-ue for unreal):
C:\reversing\my-target\.reagentlive\venv\Scripts\python.exe -I -m reagentlive status --prefix reagentlive

# Extracted release bundle:
powershell -NoProfile -ExecutionPolicy Bypass -File C:\reagentlive\release\setup.ps1 -Action Check -Project C:\reversing\my-target -Live
```

When more than one matching agent exists, add `--pid <target-process-id>`
(or `-Pid <target-process-id>` for `setup.ps1`).
The connection check is read-only. It proves connection/status, not that
engine layout or gameplay features have been live-tested. It never arms
the game-thread hook. For `unreal` targets, Unreal ops (`find`, `get`,
`each`, `script`, `ue.*`) require the game-thread tick: run
`game_thread(action="find")` (or `python -m reagentlive game-thread find --prefix reagentlive-ue`)
to check the viewport first, then ask the user before calling
`game_thread(action="arm")` (works in MCP even under `--read-only`, or via
`python -m reagentlive game-thread arm --prefix reagentlive-ue`). Follow the
investigation skill for engine work.

## 5. Optional IDA integration

Only when IDA is installed and wanted, run the checkout's or bundle's tool with
IDA's Python selected:

```powershell
python -I C:\reagentlive\ida\ida_setup.py --install
```

The tool's `--help` documents Python/loaders overrides. Check its reported
state. For a release-bundle workspace (which writes `reagentlive.json`), bind
IDA in IDA's Python console:

```python
import reagentlive_ida as rl
rl.configure(r'C:\reversing\my-target')
```

For a preview checkout without `reagentlive.json`, pass `python=` and `prefix=`
to `rl.fetch(...)` / `rl.finish(...)` (or set `REAGENTLIVE_PYTHON`,
`REAGENTLIVE_PREFIX` and `REAGENTLIVE_CODE` in the environment). Keep the
checkout/bundle and workspace in place.

## Report

Report the source (preview checkout revision or release version), selected
profile and prefix, workspace, Python environment, DLL and helper paths,
configured client and any manual client step. Distinguish installed checks from
the target connection result and any user live testing.
