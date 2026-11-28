# ReAgentLive

**Let your AI agent look inside a running game.**

ReAgentLive runs Lua inside a Windows x64 game or application. Its Python
client exposes MCP tools, a CLI and IDA integration. Matched releases ship
prebuilt binaries — `reagentlive-core.dll` (generic Windows x64),
`reagentlive-unreal.dll` (Unreal Engine) and `reagentlive-code.exe` (shared
code helper); no C++ tools or game SDK are needed to use them.

Use it with single-player or offline software you own. It provides no
anti-cheat bypass.

## Start here

Download and extract a matched release bundle from
[Releases](https://github.com/Krixx1337/ReAgentLive/releases).
Give your AI agent [the setup procedure](docs/agents/setup.md), or run:

~~~powershell
New-Item -ItemType Directory -Force C:\reversing\my-target | Out-Null
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 -Project C:\reversing\my-target -Profile core -Client claude-code
~~~

The bundle must contain `release.json`, `wheels/` and `bin/`.
Pass `-Profile core` (default) for a generic Windows x64 target or
`-Profile unreal` for an Unreal Engine target. Setup creates a dedicated Python
environment, verifies release files and wires the workspace. Then load the
selected DLL using your chosen loader.
The [setup procedure](docs/agents/setup.md) covers manual MCP registration,
checking the connection and optional IDA support.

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
| `docs/` | [User guides](docs/README.md) and agent procedures |
| `.claude/skills/reagentlive/` | Investigation skill for AI agents |
| `bin/` | Preview agent/helper binaries; matched release bundles include a manifest |

## Working on the public source

Python 3.11+ is required. From this repository's root:

~~~powershell
python -m pip install ".[mcp,test]"
python -m pytest
~~~

The source checkout is for development. Use a matched release bundle for
the scripted installation. Python, Lua, IDA and documentation contributions
are welcome; native capability requests belong in issues.

[Update an installation](docs/agents/update.md).
