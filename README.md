# ReAgentLive

**Let your AI agent look inside a running game.**

ReAgentLive runs Lua inside a Windows x64 game or application. Its Python
client gives your AI agent MCP tools, a CLI and IDA integration. The
prebuilt binaries are in `bin/`: `reagentlive-core.dll` (any Windows x64
process), `reagentlive-unreal.dll` (Unreal Engine) and
`reagentlive-code.exe` (the code helper, with the libraries it loads and
their licenses in `rizin-licenses/`). No C++ tools or game SDK are needed.

Use it with single-player or offline software you own. It provides no
anti-cheat bypass.

## Start here

Give your AI agent [the setup procedure](docs/agents/setup.md); it installs
the client, registers the MCP server and checks the connection. Then the
agent follows the [investigation skill](.claude/skills/reagentlive/SKILL.md).

| Task | Guide |
|---|---|
| Install, register MCP, check the connection | [Setup](docs/agents/setup.md) |
| Update an installation, keeping the workspace | [Update](docs/agents/update.md) |
| Add your own Lua scripts or Python commands | [Extensions](docs/extensions.md) |
| Give a target display names, native members or labels | [Host names](docs/host-names.md) |
| Open `disasm` saves in IDA, carry names both ways | [IDA loader](docs/ida-loader.md) |
| Write your own client | [Protocol](docs/protocol.md) |

This repository holds the Python client, the Lua library and scripts
(`lua/`), the IDA integration (`ida/`), the release setup script
(`scripts/setup.ps1`) and the docs. There is no public native SDK.
Contributing: [AGENTS.md](AGENTS.md). Native capability requests belong
in issues.
