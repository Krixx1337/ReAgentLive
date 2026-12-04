# Project extensions

Extend ReAgentLive with Lua; there is no native plugin SDK.

A project folder holds a `lua/` folder and, for host names, a
`reagentlive.json`. Pass its absolute path as `--project` to the CLI or MCP
server. Scripts in `DIR/lua/` appear in `describe`, described by their
header, and run with `lua_read file=...`. A project library goes first:
`file = {'DIR/lua/lib/x.lua', 'DIR/lua/y.lua'}`. Scripts go with each
call, so an edit applies on the next call with no re-inject: iterate
there. The built-in library (`unreal.*`, `shape.*` and the rest) is part
of the agent's DLL; a change to it needs a rebuild and a re-inject.

```lua
-- pawns.lua: list pawn objects in the current target.
-- args: (none)
-- returns: the matching pawn objects
-- example: python -m reagentlive tool lua_read file=C:/reversing/my-target/lua/pawns.lua
-- needs: ue
return unreal.find{class = 'Pawn', max = 20}
```

A script that changes the target runs through `lua_write`; read-only
diagnostics stay read-only.

A project for one game puts `"targets": ["MyGame"]` (exe names without
`.exe`) in the `names` section of `reagentlive.json`: its host names then
apply only there; without it they serve every agent. Lua runs in the target
under the agent's normal budgets and thread checks, so use trusted
workspaces only. Names for a target: [host names](host-names.md).
