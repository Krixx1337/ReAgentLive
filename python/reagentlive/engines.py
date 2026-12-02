"""Engine modules: an engine's Python lives in its own package beside the core (`reagentlive/<name>/`) and
hands the core one `Engine`, its package's `ENGINE`: its MCP tools, its CLI commands, its ref printers and
the argument keys its schemas take as lists of text. The core (mcp/server.py, cli/, budget/, client/) serves
them through this module and names no engine itself; `ENGINES` lists the packages, loaded on first use.

Ranks place an engine's tools and commands among the core's (a stable sort: equal ranks keep registration
order). The core's MCP tools: lua_read and lua_write 0 and 1, describe 2, the code tools 30, ida_workspace 43,
the mod tools 50, status 90. The core's CLI commands: run 0, describe 10, status 30, the code verbs 50,
ida-workspace 70, verb 80, mod 85, mcp 90.
"""
from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

ENGINES = ('ue',)


class Refused(Exception):
    """A tool's arguments refused before any call: the MCP server answers the text as a runtime refusal."""


@dataclass(frozen=True)
class Tool:
    """One MCP tool: `call(tools, arguments)` answers (a verbs.Answer) once the server has checked the arguments
    against `schema` and its required keys, or raises Refused."""
    name: str
    description: str
    schema: dict
    call: Callable[[Any, dict], Awaitable[Any]]
    rank: int
    read_only: bool = True    # False: it writes a local file or its own hook, never target memory a chunk owns
    native: bool = False      # listed only when the host names a native members file


@dataclass(frozen=True)
class Command:
    """One CLI command: `add(commands, common)` adds its subparser (common: the --pid, --prefix ... parent);
    `run(args, tools, client)` answers (a verbs.Answer the CLI prints) or returns the exit code itself."""
    name: str
    rank: int
    add: Callable[[Any, Any], None]
    run: Callable[[Any, Any, Any], Awaitable[Any]]


@dataclass(frozen=True)
class Engine:
    name: str
    tools: tuple[Tool, ...] = ()
    commands: tuple[Command, ...] = ()
    printers: dict = field(default_factory=dict)   # ref kind -> its text (a ref value to short text, or None)
    parsers: tuple = ()                            # text -> a ref value, or None
    string_lists: frozenset = frozenset()          # argument keys whose arrays hold text only


_LOADED: list[Engine] = []


def loaded() -> list[Engine]:
    """The engines, imported on first use (an engine package imports the core, so not at import time)."""
    if not _LOADED:
        _LOADED.extend(importlib.import_module(f'{__package__}.{name}').ENGINE for name in ENGINES)
    return _LOADED


def tools() -> list[Tool]:
    return [tool for engine in loaded() for tool in engine.tools]


def commands() -> list[Command]:
    return [command for engine in loaded() for command in engine.commands]


def command(name: str) -> Command | None:
    return next((command for command in commands() if command.name == name), None)


def string_lists() -> frozenset:
    return frozenset().union(*(engine.string_lists for engine in loaded()))


def ref_text(value) -> str | None:
    """A ref value (`{ref: [...], kind, ...}` on the wire) as the short text its engine's printer gives, which the
    LLM can pass back; None when it is no ref a printer knows."""
    if not isinstance(value, dict) or 'ref' not in value:
        return None
    printer = next((engine.printers[value.get('kind')] for engine in loaded()
                    if value.get('kind') in engine.printers), None)
    return printer(value) if printer else None


def parse_ref(text: str):
    """A ref's text back as its ref value (what the engine's `ue.ref`-style op takes again), or None."""
    for engine in loaded():
        for parse in engine.parsers:
            value = parse(text)
            if value is not None:
                return value
    return None


__all__ = ['ENGINES', 'Command', 'Engine', 'Refused', 'Tool', 'command', 'commands', 'loaded', 'parse_ref',
           'ref_text', 'string_lists', 'tools']
