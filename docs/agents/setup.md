# Set up ReAgentLive

Instructions an AI agent follows to install ReAgentLive for a workspace.
Run every step yourself in PowerShell; ask the user only where a step says
to, and explain any client UI step they must do. The paths below
(`C:\reagentlive`, `C:\reversing\my-target`) are examples.

## 1. Ask about the workspace (one message)

Read the workspace's existing instructions first, then ask for what is
missing in **one message**:

1. **Workspace folder:** an existing project or a new folder for notes and
   scripts. Never ask for private source or C++ tools.
2. **Profile:** which DLL to inject: `core` (default: any Windows x64
   process; `bin/reagentlive-core.dll`) or `unreal` (an Unreal Engine game;
   `bin/reagentlive-unreal.dll`). The MCP server does not depend on it.
3. **Approval mode:**

   | Answer | Mode | Behaviour |
   |---|---|---|
   | safe changes (default) | `auto` | Writes values and calls functions, saying what each does; asks before patching code, read-only data, vtables, hook slots, or arming the game thread |
   | never | `read-only` | MCP server runs with `--read-only` (no `lua_write`, no `mod_start`; it can still stop mods) |
   | everything (offline target) | `bypass` | Acts without asking |

4. **MCP client:** `claude-code` or `copilot` (`.mcp.json`), `cursor`
   (`.cursor/mcp.json`), `codex`, `antigravity`, or `manual`.
5. **Optional:** do they have a DLL loader, and do they use IDA Pro 9?

## 2a. Install from a checkout

A clone of this repository with its prebuilt `bin/`; one clone serves
every workspace. `bin/` is the latest `main` build, a preview; for a
tested version, use a release bundle (2b) instead.

```powershell
git clone --branch main --single-branch https://github.com/Krixx1337/ReAgentLive.git C:\reagentlive
New-Item -ItemType Directory -Force C:\reversing\my-target | Out-Null
python -m venv C:\reversing\my-target\.reagentlive\venv
C:\reversing\my-target\.reagentlive\venv\Scripts\python.exe -m pip install "C:\reagentlive[mcp]"
```

Python must be Windows x64, 3.11 or newer. Verify `bin/` against its sums
(no output means every file matches):

```powershell
Get-Content C:\reagentlive\bin\SHA256SUMS.txt | ForEach-Object {
  $hash, $name = $_ -split '\s+', 2
  if ((Get-FileHash "C:\reagentlive\bin\$name").Hash -ne $hash) { "MISMATCH $name" } }
```

Register the MCP server, keeping every other entry in the file:

```json
{
  "mcpServers": {
    "reagentlive": {
      "type": "stdio",
      "command": "C:\\reversing\\my-target\\.reagentlive\\venv\\Scripts\\python.exe",
      "args": ["-I", "-m", "reagentlive", "mcp", "--project", "C:\\reversing\\my-target"],
      "env": {"REAGENTLIVE_CODE": "C:\\reagentlive\\bin\\reagentlive-code.exe"}
    }
  }
}
```

- **Claude Code, Copilot, Cursor:** merge it into the workspace's MCP file.
- **Codex:** `codex mcp add reagentlive --env REAGENTLIVE_CODE=<helper> -- <python> -I -m reagentlive mcp --project <workspace>`.
- **Antigravity:** merge it without `"type"` into the user-wide
  `%USERPROFILE%\.gemini\config\mcp_config.json`. If another workspace
  already uses `reagentlive`, pick another key and pass `--name`. Reload
  under **Additional Options (...) > MCP Servers**.
- **manual:** give the user the JSON; invent no other keys.

Write `console.json`, which makes the Unreal DLL open a status window on
every inject ([mods](../mods.md#the-status-window)); it keeps an existing
on/off switch. Ask nothing; tell the user how to turn it off:

```powershell
C:\reversing\my-target\.reagentlive\venv\Scripts\python.exe -I -m reagentlive.setup console
```

One entry serves every agent on the machine, whatever game or profile: a
new game needs no config change. For `read-only` add `"--read-only"`. Add `.reagentlive/` to `.gitignore`. In the workspace's
`AGENTS.md`, without replacing what the user wrote, point at
`C:\reagentlive\.claude\skills\reagentlive\SKILL.md` and record the
approval mode with its behaviour from the table. Use a trusted workspace:
the MCP server runs the workspace's `verbs.py`.

## 2b. Install from a release bundle

From an extracted bundle (it holds `release.json`, `wheels/` and `bin/`):

```powershell
New-Item -ItemType Directory -Force C:\reversing\my-target | Out-Null
powershell -NoProfile -ExecutionPolicy Bypass -File C:\reagentlive\release\setup.ps1 -Project C:\reversing\my-target -Profile core -Client claude-code
```

Optional: `-Approval read-only|auto|bypass` (default `auto`),
`-Loader <exe>`, `-Python <python.exe>`. `-Client` takes `claude-code`,
`cursor`, `copilot` or `manual`; for Codex or Antigravity pass `manual`
and register the printed `mcp.server` as in 2a. The script verifies the
bundle, installs into `.reagentlive/venvs/`, checks it, and writes
`reagentlive.json`, the MCP config, the workspace's `AGENTS.md` block and
the user's `console.json` (the status window, on unless the user turned
it off), keeping unrelated entries. Follow any `manual_cleanup` it prints. Running
it again is safe.

## 3. Check the installation

No target is needed. Checkout:

```powershell
$env:REAGENTLIVE_CODE = 'C:\reagentlive\bin\reagentlive-code.exe'
C:\reversing\my-target\.reagentlive\venv\Scripts\python.exe -I -c "import asyncio; from reagentlive.code import Helper
async def check():
    h = Helper()
    try: print(await h.call('hello', {}, [], timeout=10))
    finally: await h.close()
asyncio.run(check())"
```

Release bundle:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\reagentlive\release\setup.ps1 -Action Check -Project C:\reversing\my-target
```

A failure prints `ok:false` and a reason: fix the reason, never skip the
check.

## 4. DLL loader (optional, once per machine)

ReAgentLive does not inject itself. Skip this if the user has a loader or
declines. Otherwise offer [Injector](https://github.com/nefarius/Injector)
(MIT, x64 command line):

```powershell
$home_ = if ($env:REAGENTLIVE_HOME) { $env:REAGENTLIVE_HOME } else { "$env:USERPROFILE\.reagentlive" }
$dir = Join-Path $home_ 'injector'
New-Item -ItemType Directory -Force $dir | Out-Null
$url = (Invoke-RestMethod https://api.github.com/repos/nefarius/Injector/releases/latest).assets |
  Where-Object name -like '*.zip' | Select-Object -First 1 -ExpandProperty browser_download_url
Invoke-WebRequest $url -OutFile "$dir\injector.zip"; Expand-Archive "$dir\injector.zip" $dir -Force
Get-ChildItem $dir -Recurse -Filter Injector.exe | Select-Object FullName
```

Use the x64 build. If antivirus quarantines it, tell the user and skip.
Load into the process the user names; never `--eject` (restart the target
instead):

```powershell
& "<x64\Injector.exe>" --process-name <target.exe> --inject "<path-to-dll>"
```

## 5. Connect to the target

The user starts their offline target and loads the profile's DLL. Reload
the MCP client if needed, then check (read-only):

```powershell
# Checkout:
C:\reversing\my-target\.reagentlive\venv\Scripts\python.exe -I -m reagentlive status
# Release bundle:
powershell -NoProfile -ExecutionPolicy Bypass -File C:\reagentlive\release\setup.ps1 -Action Check -Project C:\reversing\my-target -Live
```

With several agents running, `status` lists them in short; add
`--target <exe name or pid>` for one (`-Pid <pid>` for `setup.ps1`). This proves the connection only. On `unreal`, reflection
reads need the game-thread tick armed: the skill's loop, step 1, says how.

## 6. Optional IDA integration

Only when IDA is installed and wanted. Run the checkout's or bundle's tool:

```powershell
python -I C:\reagentlive\ida\ida_setup.py --install
```

It passes when `state` is `current`, and writes only its own path file and
loader stub ([what it checks](../ida-loader.md#install-and-check)). Rerun
it on `stale` or `missing` without asking, unless a `why` says the stub was
edited by hand. On *"no IDA Python found"*, ask for IDA's `python.exe` and
pass `--python <exe>`. On *"landed in"*, ask the user to start IDA once,
then rerun. With a release bundle, bind IDA to the workspace once per
database in IDA's Python console:

```python
import reagentlive_ida as rl
rl.configure(r'C:\reversing\my-target')
```

With a checkout, pass `prefix=` to `rl.fetch` and `rl.finish` (or set
`REAGENTLIVE_PREFIX` and `REAGENTLIVE_CODE`).

## Report

Tell installed checks apart from a live check:

```text
┌─ ReAgentLive setup complete ──────────────────────────┐
│  ✓ Source    <checkout rev or release version>        │
│  ✓ Workspace <project>                                │
│  ✓ Profile   <core (reagentlive) | unreal (...-ue)>   │
│  ✓ Check     <helper ok; live status if run>          │
│  ✓ MCP       reagentlive (<client / manual step>)     │
│  ✓ Loader    <path, user's own, or skipped>           │
│  ✓ IDA       <state or skipped>                       │
│  ✓ Mods      %USERPROFILE%\.reagentlive\mods\         │
│              <game exe>\: drop .lua files here;       │
│              they start on inject (the folder         │
│              appears after the first inject)          │
│  ✓ Window    a status window opens on inject          │
│              (on/off: "console" in console.json)      │
│                                                       │
│  ⚡ Reload MCP in <project>, load the DLL into your   │
│     offline target, and ask what to inspect.          │
└───────────────────────────────────────────────────────┘
```

For the Mods and Window lines, point a player at the gamer guide,
[mods](../mods.md): the folder, what the window shows and its common errors.
