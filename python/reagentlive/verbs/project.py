"""A host project (`--project DIR` on the MCP server and the CLI's `tool`):

    DIR/lua/          the project's scripts: `describe` lists them beside the shipped ones; lua_read runs one
                      with `file` (a project library first, say: file = {'DIR/lua/lib/x.lua', 'DIR/lua/y.lua'})
    reagentlive.json  in DIR or the nearest folder above it: its `names` section (names.py), when on; its
                      `targets` name the agents the names apply to
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from .. import names as names_module
from .. import scripts


class ProjectError(Exception):
    pass


@dataclass
class Project:
    folder: str
    names: names_module.HostNames | None = None   # the host config's names, when on (names.py)

    def serves(self, agent) -> bool:
        """The host's names apply to this agent (targets.Agent)."""
        return self.names is None or self.names.serves(agent)


def load(folder: str) -> Project:
    """The project at folder: its lua/ folder, added to the script folders, and its names. A broken names
    config fails at start, not on the first call."""
    folder = os.path.abspath(folder)
    if not os.path.isdir(folder):
        raise ProjectError(f'--project {folder}: no such folder')
    lua = os.path.join(folder, 'lua')
    if os.path.isdir(lua):
        scripts.add_folder(lua)
    try:
        names = names_module.load(folder)
    except names_module.NamesError as error:
        raise ProjectError(str(error)) from None
    return Project(folder, names)


__all__ = ['Project', 'ProjectError', 'load']
