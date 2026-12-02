# ReAgentLive

**Let your AI agent look inside a running game.**

ReAgentLive runs Lua inside a Windows x64 game or application. Its Python
client exposes MCP tools, a CLI and IDA integration. Prebuilt binaries —
`bin/reagentlive-core.dll` (generic Windows x64), `bin/reagentlive-unreal.dll`
(Unreal Engine) and `bin/reagentlive-code.exe` (shared code helper, with the analysis libraries
it loads beside it) — live in `bin/` during preview; no C++ tools or game SDK
are needed to use them.

Use it with single-player or offline software you own. It provides no
anti-cheat bypass.

## Start here (preview)

While in preview (before release ZIPs are published), clone this repository and
use the prebuilt binaries in `bin/`. Give your AI agent
[the setup procedure](docs/agents/setup.md), or run:

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[mcp]"
~~~

Load `bin/reagentlive-core.dll` (prefix `reagentlive`, generic Windows x64) or
`bin/reagentlive-unreal.dll` (prefix `reagentlive-ue`, Unreal Engine) into your
offline target using your chosen DLL loader, set `REAGENTLIVE_CODE` to
`bin/reagentlive-code.exe`, and check the connection:

~~~powershell
.\.venv\Scripts\python.exe -m reagentlive status --prefix reagentlive
# or for Unreal:
.\.venv\Scripts\python.exe -m reagentlive status --prefix reagentlive-ue
~~~

The [setup procedure](docs/agents/setup.md) covers MCP registration, approval
mode, optional IDA support, and the scripted `setup.ps1` flow for matched
release ZIP bundles once published on
[Releases](https://github.com/Krixx1337/ReAgentLive/releases).

## What you can extend

Write Lua scripts and project-specific Python commands using
[`--project`](docs/extensions.md). This repository owns the client, Lua
libraries, IDA integration, setup tools and user documentation.
There is no public native embedding SDK or C++ module interface.

| Path | What |
|---|---|
| `python/` | Python client, CLI, MCP and setup implementation |
| `lua/` | Canonical Lua libraries and scripts, also included in the wheel |
| `ida/` | IDA integration and its setup tools |
| `scripts/` | Release-bundle PowerShell setup wrapper (`setup.ps1`) |
| `docs/` | [User guides](docs/README.md) and agent procedures |
| `.claude/skills/reagentlive/` | Investigation skill for AI agents |
| `bin/` | Prebuilt preview binaries (`reagentlive-core.dll`, `reagentlive-unreal.dll`, `reagentlive-code.exe` and the libraries it loads), `SHA256SUMS.txt`, and the libraries' licenses and notice (`rizin-licenses/`) |

## Working on the public source

Python 3.11+ is required. From this repository's root:

~~~powershell
python -m pip install ".[mcp,test]"
python -m pytest
~~~

Python, Lua, IDA and documentation contributions are welcome; native capability
requests belong in issues.

[Update an installation](docs/agents/update.md).
