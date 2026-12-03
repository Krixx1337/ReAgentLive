# Project extensions

Extend ReAgentLive with Lua and Python; there is no native plugin SDK.

A workspace folder holds `verbs.py` and a `lua/` folder. Pass its absolute
path as `--project` to the CLI or MCP server. Its scripts appear in
`describe`, described by their header; each verb in `verbs.py` becomes an
MCP tool and a CLI command (`python -m reagentlive verb <name>`).

```python
from reagentlive.verbs.project import HostVerb

VERBS = [HostVerb(
    name='pawns',
    description='List pawn objects in the current target.',
    file='lua/pawns.lua',
)]
```

```lua
-- pawns.lua: list pawn objects in the current target.
-- args: (none)
-- returns: the matching pawn objects
-- example: python -m reagentlive verb pawns --project C:/reversing/my-target
-- needs: ue
return unreal.find{class = 'Pawn', max = 20}
```

A project for one game sets `TARGETS = ['MyGame']` (exe names without
`.exe`): its verbs then run only on those targets, and its host names apply
only there; without it they serve every target.

`HostVerb`'s fields (arguments, `mutating`, deadline) are documented in
[`python/reagentlive/verbs/project.py`](../python/reagentlive/verbs/project.py); check `describe` for library signatures. A
verb that changes the target sets `mutating=True` and is hidden under
`--read-only`; read-only diagnostics stay read-only. `verbs.py` runs in the
MCP server's process, so use trusted workspaces only. Lua runs in the
target under the agent's normal budgets and thread checks. Names for a
target: [host names](host-names.md).
