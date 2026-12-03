"""A host project's own verbs and scripts (`--project DIR` on the MCP server and the CLI).

    DIR/verbs.py   VERBS: a list of HostVerb, each one MCP tool and one CLI command
                   (`python -m reagentlive verb <name> key=value ...`); TARGETS (optional): the games the
                   verbs serve, by exe name without .exe (any case); a verb called on another target is
                   refused, and the host's names apply only there. Without TARGETS, every target.
    DIR/lua/       the project's scripts: `describe` lists them beside the shipped ones
    reagentlive.json  in DIR or the nearest folder above it: its `names` section (names.py), when on

A host verb runs project Lua files in order (a project library first, say; the shipped library goes along,
as with every call) with the arguments its
`args` maps from the tool's own. It is a plain chunk call: the same budget, log, errors and sessions as
lua_read, and lua_write's mutating bit when the verb says it changes the target. Its deadline is the verb's
own (`HOST_DEADLINE_US` unless it sets one), not the tick budget a bare chunk gets: a verb's first call
on a cold session reads type chains that one 4 ms tick does not hold, and its caller cannot fix the chunk.
A call's `deadline_us` overrides it. verbs.py imports only
this module; it runs in the server's process, so it is the project's own code, never the target's.
"""
from __future__ import annotations

import importlib.util
import os
from dataclasses import dataclass, field
from typing import Callable

from .. import names as names_module
from .. import scripts
from .targets import TARGET

# The most a host verb's call holds one tick unless the verb or the call says otherwise (the agent's cap,
# 50 ms by default, bounds it). A ceiling for one step no yield can split; the scripts still yield as the
# tick's budget runs low.
HOST_DEADLINE_US = 30000

# Arguments every host verb takes, beside its own.
COMMON = {'target': TARGET,
          'session': {'type': 'string', 'description': 'Keeps globals and `last` between calls.'},
          'timeout': {'type': 'number', 'exclusiveMinimum': 0},
          'max_chars': {'type': 'integer', 'minimum': 0},
          'deadline_us': {'type': 'integer', 'minimum': 1,
                          'description': f'The most the call holds one tick (default {HOST_DEADLINE_US}; at most the '
                                         "agent's cap, 50000 by default)."}}


@dataclass(frozen=True)
class HostVerb:
    name: str                     # the tool's name: lower case, digits and _
    description: str
    file: str | tuple             # the Lua file, or files run in order, relative to the project folder
    properties: dict = field(default_factory=dict)   # its own arguments, as JSON Schema properties
    required: tuple = ()
    args: Callable[[dict], list] | None = None       # its arguments as the chunk's `...` (default: none)
    mutating: bool = False        # writes the target or calls into it (lua_write's bit)
    deadline_us: int = HOST_DEADLINE_US   # the most one call holds one tick, unless the call gives its own

    def schema(self) -> dict:
        return {'type': 'object', 'additionalProperties': False, 'required': list(self.required),
                'properties': {**self.properties, **COMMON}}


class ProjectError(Exception):
    pass


@dataclass
class Project:
    folder: str
    verbs: dict[str, HostVerb]
    names: names_module.HostNames | None = None   # the host config's names, when on (names.py)
    targets: tuple[str, ...] = ()   # the exe names (lower case, no .exe) its verbs serve; () every target

    def serves(self, agent) -> bool:
        """Its verbs and names apply to this agent (targets.Agent; None: a call with no agent)."""
        return not self.targets or (agent is not None and (agent.name or '').lower() in self.targets)

    def path(self, verb: HostVerb) -> list[str]:
        return [os.path.join(self.folder, name) for name in files_of(verb)]


def files_of(verb: HostVerb) -> tuple:
    return (verb.file,) if isinstance(verb.file, str) else tuple(verb.file)


def load(folder: str, reserved: frozenset = frozenset()) -> Project:
    """The project at folder: its verbs (none when it has no verbs.py) and its lua/ folder, added to the
    script folders. Refuses a verb whose name is taken (reserved: the server's own tools) or whose file
    is missing, so a broken project fails at start, not on the first call."""
    folder = os.path.abspath(folder)
    if not os.path.isdir(folder):
        raise ProjectError(f'--project {folder}: no such folder')
    verbs: dict[str, HostVerb] = {}
    source = os.path.join(folder, 'verbs.py')
    if os.path.isfile(source):
        spec = importlib.util.spec_from_file_location(f'reagentlive_project_{abs(hash(folder))}', source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for verb in getattr(module, 'VERBS', []):
            if not isinstance(verb, HostVerb):
                raise ProjectError(f'{source}: VERBS holds {verb!r}, not a HostVerb')
            if not verb.name.replace('_', '').isalnum() or verb.name.lower() != verb.name:
                raise ProjectError(f'{source}: verb name {verb.name!r} is not lower case, digits and _')
            if verb.name in reserved or verb.name in verbs:
                raise ProjectError(f'{source}: verb {verb.name!r} is taken')
            for key, spec in verb.properties.items():
                if key in COMMON or not isinstance(spec, dict) or not ('type' in spec or 'anyOf' in spec):
                    raise ProjectError(f'{source}: verb {verb.name!r} argument {key!r} needs a type (or anyOf), '
                                       'and may not be one every verb takes')
            for name in files_of(verb):
                path = os.path.realpath(os.path.join(folder, name))
                if os.path.commonpath([path, os.path.realpath(folder)]) != os.path.realpath(folder):
                    raise ProjectError(f'{source}: verb {verb.name!r} runs {name}, outside the project folder')
                if not os.path.isfile(os.path.join(folder, name)):
                    raise ProjectError(f'{source}: verb {verb.name!r} runs {name}, which is missing')
            verbs[verb.name] = verb
        targets = getattr(module, 'TARGETS', [])
        if not isinstance(targets, (list, tuple)) or not all(isinstance(name, str) and name for name in targets):
            raise ProjectError(f'{source}: TARGETS is a list of exe names, not {targets!r}')
        targets = tuple(name[:-4].lower() if name.lower().endswith('.exe') else name.lower() for name in targets)
    else:
        targets = ()
    lua = os.path.join(folder, 'lua')
    if os.path.isdir(lua):
        scripts.add_folder(lua)
    try:
        names = names_module.load(folder)
    except names_module.NamesError as error:
        raise ProjectError(str(error)) from None
    return Project(folder, verbs, names, targets)


__all__ = ['COMMON', 'HOST_DEADLINE_US', 'HostVerb', 'Project', 'ProjectError', 'load']
