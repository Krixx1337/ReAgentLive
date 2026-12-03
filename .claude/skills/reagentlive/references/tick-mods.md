# Tick mods

A mod is Lua that runs every game tick, kept running by the agent until a
`mod_stop`. It writes, so the approval rule for `lua_write` applies
(SKILL.md, Rules), once, at `mod_start`.

- **Lifecycle:** `mod_start{name, chunk|file, replace}` sends the Lua,
  which defines `on_tick()` and optionally `on_start()` and `on_stop()`;
  the agent loads it into session `mod:<name>`, runs `on_start()` (the
  call's usual budget), then `on_tick()` once a game tick. It answers once the mod
  left `starting` (after a first second of ticks): its row (`running`,
  `waiting` or `paused`), or the error that turned it off. A running name
  is refused unless `replace: true` (stop, then start). The first
  exact-name lookup builds the session's name index (one walk, about
  0.15 s at 50,000 objects); later ones are cheap. `mod_stop{name}` (or
  `'*'`: every mod) kills the running call, runs `on_stop()` and closes the session; it answers once `on_stop()` ended
  (`on_stop_error` when it failed). `mod_list`: `id` (one per start),
  state (`starting`, `running`, `waiting`, `paused`, `stopping`,
  `off`, `stopped`), `waiting` (why; `restarting: <error>` during a
  restart), `paused` (why), strikes, restarts, ticks run, `overruns` (and
  `overrun_last_us`), `start_us` (`on_start()`'s time, not in the cost), uptime, `started_by`,
  per-tick cost (`cost_avg_us`, `cost_max_us`), note, `last_error`. At
  most 4 run at once.
- **Budget:** `on_tick()` has 2 ms of Lua a tick, soft: past it the
  row counts an `overrun` (the first one a `slow:` board event), never a
  strike. Time inside engine calls never counts. The time kills (a
  strike each): the hang guard, 500 ms of Lua on one tick without a
  yield, and the wall guard, 5 s on one tick with engine calls counted (a
  loop of slow engine calls); one engine call is never cut. Up to 500 ms
  of Lua every tick is allowed: it shows as overruns, not a kill. A
  yield is no strike: `on_tick()` goes on next tick, and the next
  `on_tick()` waits for it. `rl.budget_us()` is what is left of the 2 ms
  and of the tick; library helpers yield on their own when it runs low,
  so a walk in `on_tick()` spreads over ticks, but the mod then runs that
  much less often. Once the tick's budget is spent no further call starts
  that tick; the calls take turns starting first, so every mod still runs.
- **Cost:** warm, a proxy's number, bool or enum field costs about 1.5 us,
  an object field about 4 us, a struct or array copy 12-15 us (plus its
  garbage); a raw `mem.read` about 1 us; `unreal.alive` about 1.5 us (a
  flags read; it asks the engine once per held ref every 250 ms). An
  engine call (`p:Fn{}`) is 50-100 us in some games: the costliest thing
  in a tick. A mod that does nothing costs a few microseconds a tick
  (the driver). Read the fields you need, not whole structs, and keep the
  proxies from `on_start()` (`unreal.obj` once, not each tick).
- **Find in `on_start()`, read in `on_tick()`:** library helpers that walk
  or yield (`unreal.pawn()`, `player_controller()`, `world()`, `unreal.find`,
  `unreal.obj` by name) belong in `on_start()` (may yield).
  Keep the refs as proxies there, and read each field and index each
  function once (a first meet looks names up and may yield). `on_tick()`
  then only does proxy reads and calls (`unreal.obj(x).Field`: one tick,
  never yields). `unreal.pawn()` yields even when warm and takes several
  ticks cold: in `on_tick()` the mod skips those ticks. `unreal.set` and
  `add` may yield in their lookups (names, objects) before the write, which
  itself runs on one tick: never read an address before one and write it
  after. A whole array each tick: `unreal.array_bytes` (one read).
- **Strikes:** an error or a hang or wall guard kill is a strike and restarts the mod:
  `on_stop()` (best effort: a failing one doesn't stop the restart), then
  its text and `on_start()` again, after 0.5 s. A `stale_ref` (a map
  change) or an `agent` error restarts it free, backing off like a wait
  (below); 3 strikes turn it off with `on_stop()`. A failure in the first
  second turns the mod off at once, no strikes. A map change gives
  `stale_ref` on the old refs, and the free restart runs `on_start()` to
  find them again. A failure at the session's memory cap (`session
  memory`: the soft cap, 12 MiB by default, or the hard cap, 16 MiB) is a
  strike too, and restarts in a fresh session: the mod's globals start over.
  At the soft cap `on_stop()` still runs first, closing the old session;
  at the hard cap it is skipped, so `on_start()` may save the mod's own
  values as originals. Its text, `on_start()` and `on_stop()` each get 10 s at
  most (then killed, a strike), counted only while they could run: a
  loading screen or a stalled frame pauses that clock.
- **No game tick is a pause:** a mod runs on game-thread ticks only. Before
  the tick is armed, a disarmed tick or a loading screen shows the mod
  `paused` (no strike) with why in `paused` (`arming: ...`, `tick not
  armed: ...` or `no game tick`); it starts or resumes with the ticks. On
  a host with no game tick (the core DLL) mods stay paused.
- **Not ready is no strike:** when what the mod needs is not there yet (no
  pawn: loading, a menu), return `'not_ready'` (and a reason) from
  `on_start()` or `on_tick()`, never raise. The mod goes `waiting` and
  `on_start()` runs again after 0.5, 1, 2, 4 s, then every 5 s; from
  `on_tick()`, `on_stop()` runs first. This works in the first second too,
  so a mod can start in a menu. A half-done `on_start()` undoes its own work
  before it says so.
- **Idempotent start and stop:** a restart reruns the text and `on_start()`
  in the same session, so save originals once (`orig = orig or read()`) and
  let `on_stop()` work when its objects are gone (after a map change).
- **Lifetime:** the agent runs the mod: it outlives the client that
  started it (an MCP server's exit or reload, a CLI run). Any client
  lists and stops any mod, a read-only one too. A new agent (a new
  injection) stops every mod (`on_stop()` runs, briefly) and starts with
  none: start them again. Never call into a `mod:` session: the agent
  refuses it.
- **Watching:** `rl.note(text)` writes one line to the host's log (the
  prebuilt DLLs' `mods/<exe>/log.txt`, with every mod's start, error,
  restart and stop; kit hosts: their own log). `python -m reagentlive console` shows every agent and
  its mods (state, why one waits, strikes, restarts, cost, uptime) and a
  live tail of starts, waits, restarts, errors and notes, from any
  terminal, read-only (`--verbose`: owners and calls; `--json`: one object
  per line); `targets` counts its mods. The console's
  default player view rewrites states and events in plain words for
  players; read raw texts with `--details` or `--json`.
- **Without an AI:** `python -m reagentlive tool mod_start name=m file=m.lua
  --write` starts a mod from a file and exits once it runs; `tool mod_list`
  and `tool mod_stop name=m` work from any terminal, later.

```lua
-- mod_start{name = 'fly', chunk = <this>}: F toggles flying
local function mode(move) return string.match(move.MovementMode.name, '[^:]*$') end
local F = {Key = {KeyName = 'F'}}
function on_start()                              -- may yield: walks and lookups go here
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

## Mods that start on their own

- **The folder:** `%USERPROFILE%\.reagentlive\mods\<exe name without
  .exe>\` (`REAGENTLIVE_HOME` replaces `%USERPROFILE%\.reagentlive`), made
  on inject and named in a board event (`autoload: folder ...`). Every
  `.lua` directly in it is one mod named after its file (characters
  outside `A-Z a-z 0-9 _ . -` as `_`, 32 at most), started in name order
  on every inject. Disable one by renaming it (`fly.lua.off`) or moving it
  into a subfolder; nothing else is read. Two games with one exe name
  share a folder.
- **Consent:** dropping a mod file there is the user's consent to arm the
  game tick: the host arms it (the checked arm, never forced) only when
  the folder holds a `.lua`, and the mods sit `paused` until it runs. To
  save a finished mod, write its file there, saying so; no further
  approval at inject.
- **What they get:** the same as a mod `mod_start` starts: the agent's
  built-in library and its names file's display names, but not the host's
  native members. One file per mod, at most 1 MiB, UTF-8
  (a BOM is fine; UTF-16 is refused). They are ordinary mods: listed, any
  client stops them, at most 4 (a file past that is `off`).
- **Failures:** a file that cannot be read or started is an `off` row with
  its `last_error`; the rest still load.
- **Status window:** the Unreal DLL opens `reagentlive console` on inject
  when `console.json` (beside `mods\`) has `"console": true`; it closes
  with the game unless something failed. Toggle it when the user asks by
  flipping `console` only; never write `command`
  ([mods](../../../../docs/mods.md#the-status-window)).
- **Crash guard:** a marker in the folder lives from the start until the
  mods ran about 5 s of game ticks. Found on the next inject (another
  process), autoload is skipped once (`autoload: skipped once because the
  last start crashed`): fix or disable the mod, inject again. A crash after
  those 5 s (a mod that waits `not_ready` through a long menu, then
  crashes in the world) is not caught.
