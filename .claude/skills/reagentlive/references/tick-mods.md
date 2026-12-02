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
  `mod_list`: state (`running`, `waiting`, `stopping`, `off`), ticks run
  and skipped (live), per-tick cost (`cost_avg_us`, `cost_max_us`, from the
  agent's board), strikes, last error, uptime, and mods another client runs
  (`owner: other`). At most 2 run at once.
- **Budget:** `on_tick()` runs only when the tick's share
  (`rl.budget_us()`) is at least 500 us and at least what the last
  `on_tick()` took, else the tick is skipped: a costly mod gives way while
  the agent's own calls wait. Each tick `on_tick()` may run 2 ms at most
  (its call's deadline); past that the VM kills it. Keep it to a few reads
  and one or two engine calls, and never `rl.yield()` in it.
- **Find in `on_start()`, read in `on_tick()`:** library helpers that walk
  or yield (`unreal.pawn()`, `player_controller()`, `world()`, `find`,
  `unreal.obj` by name) belong in `on_start()` (full deadline, may yield).
  Keep the refs as proxies there, and read each field and index each
  function once (a first meet looks names up and may yield). `on_tick()`
  then only does proxy reads and calls (`unreal.obj(x).Field`: one tick,
  never yields). `unreal.pawn()` yields even when warm and takes several
  ticks cold: in `on_tick()` it overruns the deadline.
- **Strikes:** an error or a deadline overrun is a strike and restarts the mod:
  `on_stop()` (best effort: a failing one doesn't stop the restart), then
  its text and `on_start()` again. A `stale_ref` (a map
  change) or a stall (no tick for 30 s) restarts it the same way, free; 3
  strikes turn it off with `on_stop()`. A failure in the first lap (about
  1 s) turns the mod off at once, no strikes. A map change gives
  `stale_ref` on the old refs, and the free restart runs `on_start()` to
  find them again.
- **Not ready is no strike:** when what the mod needs is not there yet (no
  pawn: loading, a menu), return `'not_ready'` (and a reason) from
  `on_start()` or `on_tick()`, never raise. The mod goes `waiting` and
  `on_start()` runs again after 0.5, 1, 2, 4 s, then every 5 s; from
  `on_tick()`, `on_stop()` runs first. This works in the first lap too, so
  a mod can start in a menu. A half-done `on_start()` undoes its own work
  before it says so.
- **Idempotent start and stop:** a restart reruns the text and `on_start()`
  in the same session, so save originals once (`orig = orig or read()`) and
  let `on_stop()` work when its objects are gone (after a map change).
- **Lifetime:** the loop lives in the MCP server: mods end when it exits or
  its connection drops (even when another call reconnects at once) or is
  replaced (a takeover): no `on_stop` then, and the mod turns `off` with an
  `agent` error. Never call into a `mod:` session: the call waits behind
  the lap.
- **Watching:** `rl.note(text [, event])` sets the session's note on the
  agent's board (the driver already notes `ticks=N skipped=M` once a
  second). `python -m reagentlive console` shows every agent's sessions,
  their per-tick cost and a live tail of errors, restarts and notes, from
  any terminal, read-only (`--json`: one object per line); `status` lists
  every client's named sessions.
- **Without an AI:** `python -m reagentlive mod run <file.lua>... [--name N]`
  runs each file as a mod (named by its stem) until Ctrl+C, then stops
  them with `on_stop()`; it prints JSON lines (`start`, `change`, `stop`,
  `exit`) and exits 1 once no mod is left running.

```lua
-- mod_start{name = 'fly', chunk = <this>}: F toggles flying
local function mode(move) return string.match(move.MovementMode.name, '[^:]*$') end
local F = {Key = {KeyName = 'F'}}
function on_start()                              -- full deadline: walks and lookups go here
  local pawn = unreal.pawn()
  if not pawn then return 'not_ready', 'no pawn' end   -- loading or a menu: wait, no strike
  pc = unreal.obj(unreal.player_controller())
  move = unreal.obj(pawn).CharacterMovement
  pc:IsInputKeyDown(F); mode(move)               -- first meets look names up: warm them here
  local _ = move.SetMovementMode                 -- indexing a function warms it, no call
  held, flying = false, false
end
function on_tick()                               -- proxy reads and calls only: one tick, no yield
  local key = pc:IsInputKeyDown(F)               -- const: a read
  if key and not held then
    flying = not flying
    if not flying then move:SetMovementMode{NewMovementMode = 'MOVE_Walking', NewCustomMode = 0} end
  end
  held = key
  if flying and mode(move) ~= 'MOVE_Flying' then
    move:SetMovementMode{NewMovementMode = 'MOVE_Flying', NewCustomMode = 0}
  end
end
function on_stop()                               -- may run after a map change: the refs are gone
  if flying and move then
    pcall(function() move:SetMovementMode{NewMovementMode = 'MOVE_Walking', NewCustomMode = 0} end)
  end
  flying = false
end
```
