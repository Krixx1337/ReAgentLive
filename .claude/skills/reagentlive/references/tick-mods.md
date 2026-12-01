# Tick mods

A mod is Lua that runs every game tick, kept running by the MCP server.
It writes, so the approval rule for `lua_write` applies (SKILL.md, Rules).

- **Lifecycle:** `mod_start{name, chunk|file}` runs the Lua, which defines
  `on_tick()` and optionally `on_start()` and `on_stop()`, in session
  `mod:<name>`, then `on_start()` and `on_tick()` once a tick. It answers
  after a first lap of about 1 s (ticks run, or the error). `mod_stop`
  cancels the loop, runs `on_stop()` with a full deadline, and closes the
  session. `mod_list`: state, ticks run and skipped (counted per lap, about
  a minute), strikes, last error, uptime. At most 2 run at once.
- **Budget and strikes:** `on_tick()` runs only when the tick's share
  (`rl.budget_us()`) is at least 500 us, else the tick is skipped; keep it
  to a few reads and one or two engine calls, and never `rl.yield()` in it.
  An error or a deadline overrun is a strike and restarts the mod (its
  text and `on_start()` again); a `stale_ref` (a map change) or a stall
  (no tick for 30 s) restarts it free; 3 strikes turn it off with `on_stop()`. A start that fails is off
  at once. Find objects again each tick, or when nil: a missing pawn is
  normal while a map loads.
- **Lifetime:** the loop lives in the MCP server: mods end when it exits or
  its connection drops (no `on_stop` then). Never call into a `mod:`
  session: the call waits behind the lap.

```lua
-- mod_start{name = 'fly', chunk = <this>}: F toggles flying
function on_tick()
  local p = unreal.pawn()
  if not p then return end                       -- loading: nothing this tick
  local key = unreal.obj(unreal.player_controller()):IsInputKeyDown{Key = {KeyName = 'F'}}  -- const: a read
  local move = unreal.obj(p).CharacterMovement
  if key and not held then
    flying = not flying
    if not flying then unreal.set(move, 'MovementMode', 1) end   -- Walking
  end
  held = key
  if flying and move.MovementMode.value ~= 5 then unreal.set(move, 'MovementMode', 5) end   -- Flying
end
function on_stop()
  local p = flying and unreal.pawn()
  if p then unreal.set(unreal.obj(p).CharacterMovement, 'MovementMode', 1) end
end
```
