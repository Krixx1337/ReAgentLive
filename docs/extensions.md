# Project extensions

The public extension layer is Lua and Python. Load the prebuilt agent;
there is no native plugin SDK or C++ build step.

Create a workspace with `verbs.py` and a `lua/` folder. Pass its absolute
path as `--project` to the CLI or MCP server. Project scripts appear in
`describe`; their headers state their purpose, arguments and requirements.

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

Check `describe` for the actual function signatures before adapting an
example. A verb that changes the target sets `mutating=True`; read-only
diagnostics must stay read-only. Python project code runs in the client
process. Lua files run in the target under the agent's normal budgets and
thread checks. The [skill](../.claude/skills/reagentlive/SKILL.md) owns the
investigation and approval rules. Readable names, native members and labels
for code tools come from the `names` section of the host's
`reagentlive.json` ([host names](host-names.md)).
