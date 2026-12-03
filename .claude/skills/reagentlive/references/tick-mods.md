# Tick mods

A mod is Lua that runs every game tick, kept running by the MCP server.
It writes, so the approval rule for `lua_write` applies (SKILL.md, Rules).

- **Lifecycle:** `mod_start{name, chunk|file}` runs the Lua, which defines
  `on_tick()` and optionally `on_start()` and `on_stop()`, in session
  `mod:<name>`, then `on_start()` (its own call, full deadline), then
  `on_tick()` once a tick. It answers after `on_start()` and a first lap
  of 1 s (ticks run, or the error; `state: stopped` when a `mod_stop` came
  first). The first exact-name lookup builds the session's name index (one
  walk, about 0.15 s at 50,000 objects); later ones are cheap.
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
  (its call's deadline, fresh each tick); past that the VM kills it (a
  strike). A yield is no strike: `on_tick()` goes on next tick with a fresh
  2 ms, and the next `on_tick()` waits for it. Library helpers yield on
  their own before the deadline, so a walk in `on_tick()` spreads over
  ticks instead of overrunning, but the mod then runs that much less often.
- **Cost:** warm, a proxy's number, bool or enum field costs about 1.5 us,
  an object field about 4 us, a struct or array copy 12-15 us (plus its
  garbage); a raw `mem.read` about 1 us; `unreal.alive` about 1.5 us (a
  flags read; it asks the engine once per held ref every 250 ms). An
  engine call (`p:Fn{}`) is 50-100 us in some games: the costliest thing
  in a tick. A mod that does nothing shows about 14 us on the board
  (the driver). Read the fields you need, not whole structs, and keep the
  proxies from `on_start()` (`unreal.obj` once, not each tick).
- **Find in `on_start()`, read in `on_tick()`:** library helpers that walk
  or yield (`unreal.pawn()`, `player_controller()`, `world()`, `find`,
  `unreal.obj` by name) belong in `on_start()` (full deadline, may yield).
  Keep the refs as proxies there, and read each field and index each
  function once (a first meet looks names up and may yield). `on_tick()`
  then only does proxy reads and calls (`unreal.obj(x).Field`: one tick,
  never yields). `unreal.pawn()` yields even when warm and takes several
  ticks cold: in `on_tick()` the mod skips those ticks.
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
  its connection drops (even when another call reconnects at once): no
  `on_stop` then, and the mod turns `off` with an `agent` error. A second
  client (another MCP server, the CLI, the console) is fine: it has its own
  connection and sessions and sees the mod as `owner: other`. Only another
  agent (a new injection) takes over, and that ends every client's mods.
  Never call into a `mod:` session: the call waits behind the lap.
- **Watching:** `rl.note(text [, event])` sets the session's note on the
  agent's board (the driver already notes `ticks=N skipped=M` once a
  second). `python -m reagentlive console` shows every agent's sessions,
  their per-tick cost and a live tail of errors, restarts and notes, from
  any terminal, read-only (`--json`: one object per line); `status` lists
  every client's named sessions.
- **Without an AI:** `python -m reagentlive mod run <file.lua>... [--name N]`
  runs each file as a mod (named by its stem) until Ctrl+C, then stops
  them with `on_stop()`; it prints JSON lines (`start`, `change`, `stop`,
  `exit`) and exits 1 once no mod is left running. `mod list` prints every
  client's mods from the board (state, ticks, cost). There is no `mod
  stop`: a mod's loop lives in the process that started it, so another
  process can't stop it cleanly (`on_stop()` must run there); stop it
  where it runs (Ctrl+C, or `mod_stop` in that MCP server).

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
