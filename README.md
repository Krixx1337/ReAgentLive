# ReAgentLive

**Let your AI agent look inside a running game.**

ReAgentLive is a small DLL you load into a running Windows x64 game. This repo is
everything on the outside: the Python client, the MCP server, the CLI, the Lua
scripts the DLL runs, the IDA loader, the docs and the agent skill.

The DLL itself is **not built from this repo**. The prebuilt files are in
[`bin/`](bin/) (with `SHA256SUMS.txt`): `reagentlive-unreal.dll` (the agent, for
any UE5 game) and `reagentlive-code.exe` (the code helper).

> **Offline use only.** ReAgentLive is a reverse-engineering and debugging tool
> for single-player or offline software you own. It contains no anti-cheat bypass
> and none is planned. Don't use it online.

## Quick start

1. Take `bin/reagentlive-unreal.dll` and `bin/reagentlive-code.exe`.
2. Load the DLL into your game with any DLL loader you like.
3. Install the client: `pip install ./python` (Python 3.11+).
4. Point your agent at it: `python -m reagentlive mcp` (MCP server), or drive it
   from the command line with `python -m reagentlive --help`.
5. Give your agent the skill in [`.claude/skills/reagentlive`](.claude/skills/reagentlive/SKILL.md).

## What is here

| Path | What |
|---|---|
| `python/` | client, MCP server, CLI, tests (`cd python && pytest tests`) |
| `scripts/` | the Lua library and scripts the DLL runs |
| `ida/`, `tools/` | the IDA loader and its setup script |
| `docs/` | the [wire protocol](docs/protocol.md); usage lives in the skill below (more docs later) |
| `.claude/skills/reagentlive/` | skill for AI agents |

## Status

The core DLL is closed source. Python and Lua changes are welcome as pull
requests. If you need something the Lua side can't do, open an issue with the
evidence (what you tried, what was too slow or missing).
