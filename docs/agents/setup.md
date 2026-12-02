# Set up ReAgentLive

Instructions an AI agent follows to install ReAgentLive for a workspace.
Run every step yourself; ask the user only where a step says to. Use PowerShell.

## 1. Ask about the workspace (one message)

Right now (preview), use a clone of this repository and its prebuilt binaries
in `bin/`. When a matched release ZIP bundle (containing `release.json`,
`wheels/` and `bin/`) is available later, use section 2b instead.

Read existing workspace instructions first, then ask for any missing inputs
in **one message**:

1. **Workspace folder:** existing project or a new folder for notes and scripts
   (does not need to build a mod; never request private source or C++ tools).
2. **Target type (profile):**
   - `core` (default): any Windows x64 process (`bin/reagentlive-core.dll`,
     prefix `reagentlive`, Lua/memory/native-object inspection + code helper).
   - `unreal`: Unreal Engine game (`bin/reagentlive-unreal.dll`, prefix
     `reagentlive-ue`, core plus Unreal reflection/bytecode/calls/`game_thread`).
3. **Approval mode:**

   | Answer | Mode | Behaviour |
   |---|---|---|
   | safe changes (default) | `auto` | Omits `--read-only`; writes values and calls functions saying what each does; asks before code, read-only data, vtables, hook slots or `game_thread` `arm` |
   | never | `read-only` | Passes `--read-only` to MCP (`lua_write` off; `game_thread` still available when explicitly approved) |
   | everything (offline target) | `bypass` | Omits `--read-only`; agent acts without prompting |

4. **MCP client:** `claude-code` (`.mcp.json`), `copilot` (`.mcp.json`),
   `cursor` (`.cursor/mcp.json`), `codex` (CLI registration), `antigravity`
   (`%USERPROFILE%\.gemini\config\mcp_config.json`), or `manual`.
5. **Optional tools:** whether they already have a DLL loader or want
   [Injector](https://github.com/nefarius/Injector) (MIT x64 CLI loader), and
   whether they use IDA Pro 9 and want live decompiling.

## 2a. Install from a preview checkout (using `bin/`)

Clone the preview branch once into a shared folder (such as `C:\reagentlive`,
reusable across target workspaces) if you do not already have a checkout,
create the workspace and a dedicated Windows x64 Python 3.11+ virtual
environment, and install the checkout with MCP dependencies:

```powershell
git clone --branch v2-preview --single-branch https://github.com/Krixx1337/ReAgentLive.git C:\reagentlive
New-Item -ItemType Directory -Force C:\reversing\my-target | Out-Null
python -m venv C:\reversing\my-target\.reagentlive\venv
C:\reversing\my-target\.reagentlive\venv\Scripts\python.exe -m pip install "C:\reagentlive[mcp]"
```

Verify the prebuilt binaries in `C:\reagentlive\bin\` against
`C:\reagentlive\bin\SHA256SUMS.txt` (`Get-FileHash -Algorithm SHA256`), then
register the MCP server while preserving all unrelated MCP entries and user
files:

- **Claude Code / Copilot (`.mcp.json`) or Cursor (`.cursor/mcp.json`):**

```json
{
  "mcpServers": {
    "reagentlive": {
      "type": "stdio",
      "command": "C:\\reversing\\my-target\\.reagentlive\\venv\\Scripts\\python.exe",
      "args": [
        "-I", "-m", "reagentlive", "mcp",
        "--prefix", "reagentlive",
        "--project", "C:\\reversing\\my-target"
      ],
      "env": {
        "REAGENTLIVE_CODE": "C:\\reagentlive\\bin\\reagentlive-code.exe"
      }
    }
  }
}
```

- **Codex:**

```powershell
codex mcp add reagentlive --env REAGENTLIVE_CODE=C:\reagentlive\bin\reagentlive-code.exe -- C:\reversing\my-target\.reagentlive\venv\Scripts\python.exe -I -m reagentlive mcp --prefix reagentlive --project C:\reversing\my-target
```

- **Antigravity (`%USERPROFILE%\.gemini\config\mcp_config.json`):** merge into
  the user-global `mcpServers` object without `"type": "stdio"` (preserve
  existing entries; pick a distinct server key and pass `--name` if another
  workspace already uses `reagentlive`), then reload via **Additional Options
  (...) > MCP Servers**:

```json
{
  "mcpServers": {
    "reagentlive": {
      "command": "C:/reversing/my-target/.reagentlive/venv/Scripts/python.exe",
      "args": [
        "-I", "-m", "reagentlive", "mcp",
        "--prefix", "reagentlive",
        "--project", "C:/reversing/my-target"
      ],
      "env": {
        "REAGENTLIVE_CODE": "C:/reagentlive/bin/reagentlive-code.exe"
      }
    }
  }
}
```

- **Other clients (`manual`):** emit the JSON server config above for the user
  to add in their client's UI; do not invent configuration keys.

Use `"reagentlive-ue"` for `--prefix` when selecting `unreal`, and add
`"--read-only"` when the user chooses `read-only`. Add
`.reagentlive/` to `.gitignore` if needed, and point workspace `AGENTS.md` at
`C:\reagentlive\.claude\skills\reagentlive\SKILL.md` without replacing user
instructions or a user-owned skill. Use a trusted workspace: activating its
MCP server intentionally loads project Python commands from `verbs.py`.

## 2b. Install from a release ZIP bundle (when available)

When using an extracted release bundle (which includes `release.json`,
`wheels/` and `bin/`), run its script from PowerShell with absolute paths:

```powershell
New-Item -ItemType Directory -Force C:\reversing\my-target | Out-Null
powershell -NoProfile -ExecutionPolicy Bypass -File C:\reagentlive\release\setup.ps1 -Project C:\reversing\my-target -Profile core -Client claude-code
```

Supported `-Client` values are `claude-code`, `cursor`, `copilot` and `manual`
(for Codex, pass `-Client manual` and register with `codex mcp add` using the
emitted `mcp.server`; for Antigravity, pass `-Client manual` and merge
`mcp.server` without `"type"` into
`%USERPROFILE%\.gemini\config\mcp_config.json`). Optional arguments: `-Profile core|unreal` (default
`core`), `-Loader C:\tools\loader.exe`, `-Approval read-only|auto|bypass`
(default `auto`), and
`-Python C:\Python\python.exe`. `setup.ps1` verifies `release.json` hashes,
creates a dedicated environment under `.reagentlive/venvs/`, installs the wheel,
runs runtime/helper checks, and writes `reagentlive.json` and MCP config while
preserving unrelated entries and user files. Follow any emitted
`manual_cleanup` step when switching clients.

## 3. Check the installation

For a preview checkout, verify the installed client and code helper handshake
(no target DLL needed):

```powershell
$env:REAGENTLIVE_CODE = 'C:\reagentlive\bin\reagentlive-code.exe'
C:\reversing\my-target\.reagentlive\venv\Scripts\python.exe -I -m reagentlive --help
C:\reversing\my-target\.reagentlive\venv\Scripts\python.exe -I -c "import asyncio,os; from reagentlive.code import Helper
async def check():
    h = Helper(os.environ['REAGENTLIVE_CODE'])
    try: print(await h.call('hello', {}, [], timeout=10))
    finally: await h.close()
asyncio.run(check())"
```

For an extracted release bundle, run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\reagentlive\release\setup.ps1 -Action Check -Project C:\reversing\my-target
```

Check verifies release hashes, workspace configuration, installed package
version, Lua resources, MCP import and the code helper handshake. A failure
returns `ok:false` and a reason; fix that reason rather than bypassing a check.
Rerunning setup is supported.

## 4. Optional DLL loader (once per machine)

ReAgentLive does not inject itself. Skip if the user already has a loader or
declined. If the user wants [Injector](https://github.com/nefarius/Injector)
(MIT, third-party x64 CLI loader):

```powershell
$rlHome = if ($env:REAGENTLIVE_HOME) { $env:REAGENTLIVE_HOME } else { Join-Path $env:USERPROFILE '.reagentlive' }
$dir = Join-Path $rlHome 'injector'
New-Item -ItemType Directory -Force $dir | Out-Null
$url = (Invoke-RestMethod https://api.github.com/repos/nefarius/Injector/releases/latest).assets |
  Where-Object name -like '*.zip' | Select-Object -First 1 -ExpandProperty browser_download_url
Invoke-WebRequest $url -OutFile "$dir\injector.zip"
Expand-Archive "$dir\injector.zip" $dir -Force
Get-ChildItem $dir -Recurse -Filter Injector.exe | Select-Object FullName
```

Use the x64 binary. If antivirus quarantines it, tell the user and skip.
Load the chosen DLL into a process the user names (never `--eject`; restart
the target instead):

```powershell
& "<x64\Injector.exe>" --process-name <target.exe> --inject "<path-to-dll>"
& "<x64\Injector.exe>" --process-id <pid> --inject "<path-to-dll>"
```

## 5. Connect to the target

Have the user start their offline target and load the chosen DLL
(`bin/reagentlive-core.dll` for `core`, or `bin/reagentlive-unreal.dll` for
`unreal`). Reload the MCP configuration in the client if needed, then verify
the read-only connection:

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

## 6. Optional IDA integration

Only when IDA is installed and wanted, run the checkout's or bundle's tool with
IDA's Python selected:

```powershell
python -I C:\reagentlive\ida\ida_setup.py --install
```

It passes when `state` is `current`; it writes only ReAgentLive's path file and
loader stub. Rerun it whenever a check says `stale` or `missing`, without asking,
unless a `why` says the stub was edited by hand (`--install` would overwrite the
edits). On *"no IDA Python found"*, ask for IDA's
`python.exe` and pass `--python <exe>`. On *"landed in"* (Microsoft Store
Python before IDA created its user folder), ask the user to start IDA once and
rerun. For a release-bundle workspace (which writes `reagentlive.json`), bind
IDA in IDA's Python console:

```python
import reagentlive_ida as rl
rl.configure(r'C:\reversing\my-target')
```

For a preview checkout without `reagentlive.json`, pass `prefix=` to
`rl.fetch(...)` / `rl.finish(...)` (or set `REAGENTLIVE_PREFIX` and
`REAGENTLIVE_CODE`); the interpreter is found by itself (`ida_setup.py`
`client` says which; `python=` pins one). Keep the
checkout/bundle and workspace in place.

## Report

Summarize the result clearly (distinguishing installed checks from any live
target check):

```text
┌─ ReAgentLive setup complete ──────────────────────────┐
│  ✓ Source    <checkout rev or release version>        │
│  ✓ Workspace <project>                                │
│  ✓ Profile   <core (reagentlive) | unreal (...-ue)>   │
│  ✓ Binaries  <dll>, <helper>                          │
│  ✓ Check     <client + helper ok; live status if run> │
│  ✓ MCP       reagentlive (<client / manual step>)     │
│  ✓ Loader    <path, user's own, or skipped>           │
│  ✓ IDA       <state or skipped>                       │
│                                                       │
│  ⚡ Reload MCP in <project>, inject the DLL into your │
│     offline target, and ask what to inspect.          │
└───────────────────────────────────────────────────────┘
```
