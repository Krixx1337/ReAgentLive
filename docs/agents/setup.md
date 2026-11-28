# Set up a prebuilt release

Instructions an AI agent follows to install ReAgentLive for a workspace.

## 1. Establish the inputs

Use an extracted release bundle downloaded from the project's release
page. A source checkout's preview binaries alone are not an installable
bundle: setup requires its matching wheel and `release.json`.

Use the user's chosen workspace, agent profile, MCP client and DLL loader. A
workspace can be an existing project or a new folder for target notes and
scripts; it does not need to build a mod. Do not request private source or C++
tools. Choose `-Profile core` (default) for a generic Windows x64 target
(`bin/reagentlive-core.dll`, prefix `reagentlive`, Lua/memory/native-object
inspection and code helper) or `-Profile unreal` for an Unreal Engine target
(`bin/reagentlive-unreal.dll`, prefix `reagentlive-ue`, core plus Unreal
modules). Choose `manual` when the client is not one of the file formats
supported by setup. Read existing workspace instructions before choosing
approval. Setup defaults to `read-only`; choose `auto` or `bypass` only when
the user has authorized that policy.

## 2. Install and configure

Create the chosen workspace if it does not exist. Run the bundle's script
from PowerShell, using absolute paths:

```powershell
New-Item -ItemType Directory -Force C:\reversing\my-target | Out-Null
powershell -NoProfile -ExecutionPolicy Bypass -File C:\reagentlive\release\setup.ps1 -Project C:\reversing\my-target -Profile core -Client claude-code
```

Supported client file formats are `claude-code`, `cursor` and `copilot`.
Claude Code and native Copilot share `.mcp.json`; Cursor uses
`.cursor/mcp.json`. When changing clients, setup removes only a recognized
old generated registration. Follow any emitted `manual_cleanup` step for
a client registered manually.
For another client, pass `-Client manual`; use the emitted `mcp.server`
configuration to register the server through that client's supported
configuration or UI. Do not invent configuration keys for a client.

The bootstrap checks Windows x64 and Python 3.11+, verifies the release
manifest and artifact hashes, creates a dedicated environment under the
workspace's `.reagentlive/venvs/`, installs the wheel with MCP dependencies,
then checks the installed runtime before writing workspace configuration.
Dependency installation needs network access or a populated pip cache.
If Python is missing, install an x64 Python 3.11+ interpreter and rerun;
`-Python C:\Python\python.exe` selects a specific interpreter.

Optional setup arguments: `-Profile core|unreal` selects the agent DLL and
prefix (default `core`); `-Loader C:\tools\loader.exe` records an existing
loader; `-Approval read-only|auto|bypass` selects the workspace policy.
The manifest detects modified files; it does not authenticate an untrusted
download. Use a release obtained from the project.

Setup keeps unrelated MCP entries and user instructions. It refuses to
replace a conflicting user-owned skill. `reagentlive.json` records the
absolute runtime/environment paths and selected options; it is specific
to this machine. Custom scripts and notes remain in the workspace.
Use a trusted workspace: activating its MCP server intentionally loads
project Python commands from `verbs.py`.

## 3. Check the installation

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\reagentlive\release\setup.ps1 -Action Check -Project C:\reversing\my-target
```

Check verifies release hashes, workspace configuration, installed package
version, Lua resources, MCP import and the code helper handshake. It does
not load a DLL into a target. A failure returns `ok:false` and a reason;
fix that reason rather than bypassing a check. Rerunning setup is supported.

## 4. Connect to the target

Have the user start their offline target and load the emitted `dll` path
using their selected DLL loader. Recording a loader does not run it.
Reload the MCP configuration in the client if needed, then run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\reagentlive\release\setup.ps1 -Action Check -Project C:\reversing\my-target -Live
```

When more than one matching agent exists, add `-Pid <target-process-id>`.
The connection check is read-only. It proves connection/status, not that
engine layout or gameplay features have been live-tested. It never arms
the game-thread hook. Follow the investigation skill for engine work.

## 5. Optional IDA integration

Only when IDA is installed and wanted, run the bundle's tool with IDA's
Python selected:

```powershell
python -I C:\reagentlive\release\ida\ida_setup.py --install
```

The tool's `--help` documents Python/loaders overrides. Check its reported
state, then bind IDA to the installed workspace in IDA's Python console:

```python
import reagentlive_ida as rl
rl.configure(r'C:\reversing\my-target')
```

This selects the workspace's installed Python, agent prefix and helper.
Keep the bundle and workspace in place. IDA imports its package from the
bundle; native analysis uses the matched workspace environment.

## Report

Report the release version, selected profile and prefix, workspace, Python
environment, DLL and helper paths, configured client and any manual client
step. Distinguish installed checks from the target connection result and any
user live testing.
