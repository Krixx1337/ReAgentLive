# Tick mods

A mod is Lua that runs every game tick, kept running by the MCP server.
It writes, so the approval rule for `lua_write` applies (SKILL.md, Rules).

- **Lifecycle:** `mod_start{name, chunk|file}` runs the Lua, which defines
  `on_tick()` and optionally `on_start()` and `on_stop()`, in session
  `mod:<name>`, then `on_start()` (its own call, full deadline), then
  `on_tick()` once a tick. It answers after a first lap of about 1 s
  (ticks run, or the error; `state: stopped` when a `mod_stop` came first).
  `mod_stop` cancels the loop, runs `on_stop()` with a full deadline, and
  closes the session; it finishes even when its own request is cancelled.
  `mod_list`: state (`running`, `stopping`, `off`), ticks run and skipped
  (counted per lap, about a minute), strikes, last error, uptime. At most 2
  run at once.
- **Budget and strikes:** `on_tick()` runs only when the tick's share
  (`rl.budget_us()`) is at least 500 us and at least what the last
  `on_tick()` took, else the tick is skipped: a costly mod gives way while
  the agent's own calls wait. Each tick `on_tick()` may run 2 ms at most
  (its call's deadline); past that the VM kills it. Keep it to a few reads
  and one or two engine calls, and never `rl.yield()` in it.
  An error or a deadline overrun is a strike and restarts the mod:
  `on_stop()` (best effort: a failing one doesn't stop the restart), then
  its text and `on_start()` again. A `stale_ref` (a map
  change) or a stall (no tick for 30 s) restarts it the same way, free; 3
  strikes turn it off with `on_stop()`. A start that fails is off at once.
  Find objects again each tick, or when nil: a missing pawn is normal while
  a map loads.
- **Idempotent start and stop:** a restart reruns the text and `on_start()`
  in the same session, so save originals once (`orig = orig or read()`) and
  let `on_stop()` work when its objects are gone (after a map change).
- **Lifetime:** the loop lives in the MCP server: mods end when it exits or
  its connection drops (even when another call reconnects at once) or is
  replaced (a takeover): no `on_stop` then, and the mod turns `off` with an
  `agent` error. Never call into a `mod:` session: the call waits behind
  the lap.

```lua
-- mod_start{name = 'fly', chunk = <this>}: F toggles flying
local function mode(move) return string.match(move.MovementMode.name, '[^:]*$') end
function on_tick()
  local p = unreal.pawn()
  if not p then return end                       -- loading: nothing this tick
  local key = unreal.obj(unreal.player_controller()):IsInputKeyDown{Key = {KeyName = 'F'}}  -- const: a read
  local move = unreal.obj(p).CharacterMovement
  if key and not held then
    flying = not flying
    if not flying then move:SetMovementMode{NewMovementMode = 'MOVE_Walking', NewCustomMode = 0} end
  end
  held = key
  if flying and mode(move) ~= 'MOVE_Flying' then
    move:SetMovementMode{NewMovementMode = 'MOVE_Flying', NewCustomMode = 0}
  end
end
function on_stop()
  local p = flying and unreal.pawn()
  if p then unreal.obj(p).CharacterMovement:SetMovementMode{NewMovementMode = 'MOVE_Walking', NewCustomMode = 0} end
  flying = false
end
```
