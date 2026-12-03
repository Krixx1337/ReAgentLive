# Status, errors and limits

## `targets` and `describe`

- `modules`: each module's state. `ue` `ready` reads objects; `ready;
  layout groups off: ...` reads objects and names but not the groups it
  lists (`return ue.layout().groups` says why each failed); `engine calls
  off: <why>`: no `ue.call`/`call_pure`/`text`; `locating` or
  `off: <why>`: core reads only (`mem.*`).
- `modules: {"unknown": why}` (in `targets`): the agent was busy past
  1.5 s or its tick is stale; the rest of the row still holds. Ask again,
  or `describe` it alone with a longer `timeout`.
- `forced: true` (in `targets`): this agent took over from one that never
  acknowledged its stop, so the old agent's hooks may still be in place.
- `engine_tick_age_ms` (in `targets`) missing or large: no game-thread tick, so every
  `ue` op is `unavailable`; core reads still answer. `draw` `ready: tick off
  until armed`: its ops answer but the game-thread tick is off (below).
- Where a `draw` module gives that tick, `unreal.draw_find()` in `lua_read` (or
  `draw.find()`) checks the viewport's entry 4 and writes nothing (`mode`
  `found`, with `entry_in_code` and `prologue`; `prologue: "unchecked"` is
  normal on the standalone Unreal DLL because a generic host supplies no
  target-specific prologue). Arming (`unreal.draw_arm()` in `lua_write`;
  `force = true` only when the user overrides a failed check; a read-only
  MCP server cannot arm) follows the host notes, else the
  user's call (SKILL.md, Rules); `draw.state()` reads, `draw.off()` (`lua_write`) restores the table.

## The server's code

`targets` `code`: `version`, `python` and `lua` hashes, and `stale` when
the Python or the host config (`reagentlive.json`) on disk differs from
what runs (`stale_files`). `reload: auto`
reloads by itself once no call runs; `reload` reloads now and ends named
sessions (tick mods run in the agent and go on). `reload: off` (`--no-reload`): the user
restarts the server. `front_stale`: the user restarts the MCP client. Lua
is read per call, never stale. `tools_changed` {added, removed, changed} in an
answer: the server's tools differ from your tool list (new, dropped, or
reworded or with other parameters: `changed`); ask
the user to reconnect the MCP server or restart the client, and meanwhile
reach the feature through `lua_read` (most tools are a library function).

## "Did you mean"

The library names the closest names (any case, edit distance) when a name
misses; take the suggestion, or `describe` / `unreal.fields` /
`unreal.functions` when there is none:

- `unreal has no feild_find; did you mean field_find?`: a library name
  (`unreal`, `diff`, `native`, `shape`). Test an optional member with
  `rawget(unreal, 'name')`, never `if unreal.name`.
- `unreal.find: no option clas; did you mean class? (options: ...)`: an
  option key the entry point does not take (once silently dropped).
- `no field Helth in X; did you mean Health?`, `no function ...`, `takes no
  parameter ...`: a field, function or parameter of the live class.
- `no object named x; did you mean X?`: only names differing in case; else
  it says `unreal.find{name = ...}` searches by part.
- `unreal.obj: X (Class) has no field or function Y; did you mean Z?`: a
  proxy's miss (`class X has no function Y` on a statics proxy).
- `unreal.obj: Fn needs every input; missing A (IntProperty) (its inputs:
  ...)`: give each by name, the world for a world context; `takes its
  inputs by name` for `{1, 2}`.
- `unreal.obj: Location is a frozen copy of a Vector struct`: a read value
  is a copy; write with `unreal.set` (lua_write). `a proxy reads only`:
  the same for `p.Field = v`.

## Error kinds

Read the returned error message before retrying; a refusal describes the failed check.
The same refusal three times: stop and fix the call, never retry it again.

| Kind | Do |
|---|---|
| `compile`, `runtime` | Fix the chunk; the message names the op and its signature, the traceback the line |
| `stale_ref` | The object is gone or replaced: find it again |
| `fault` | Unreadable memory: check the address. A backstop fault closed the session (the next call says so); its message names the op it hit in (or the last op entered), its traceback the chunk's line, and "inside the agent's own code" means the agent faulted, not your chunk's logic: report it, don't rework the chunk |
| `unavailable` | Not on the game thread (no engine tick yet, or none for a while: `unreal.draw_find()`, then `unreal.draw_arm()` when the host allows; a loading screen pauses it, so call again first), the module not ready, or a layout group off: wait, use core reads, or report the group's reason |
| `limit` | The hang guard, a memory cap, the result's caps or the timeout: narrow the chunk or yield first; raise the limit last |
| `agent` | Replaced, stalled or gone: rerun. `no agent: inject the DLL`: the target has no agent; injecting it is the user's step, so ask. `agents are live` or `names 2 agents`: pick one from the list as `target`. `the target process N exited`: the game closed or crashed; once the user starts it again with the agent, the next call connects (a notice says so). `reloading`: the server restarted its Python during the call, which may have run: check before rerunning a write. `failed to load`: the server's Python has an error (the message quotes it); after the fix the next call retries |
| `helper` | The code helper crashed or timed out; it restarts on the next call: rerun, or narrow the call |

`hang guard: 500 ms of Lua on one tick without a yield`: the chunk held
one frame of the game that long. Yield in your own loop
(`if rl.budget_us() < 1000 then rl.yield() end`) or ask for less a call
(`n`, `max`, fewer objects). There is no limit to raise.
`wall guard: 5000 ms on one tick without a yield, engine calls included`:
the same with engine calls counted (a loop of slow ones): `rl.yield()`
between them.
The `status` line `held one tick N us, over the 4000 us tick budget (soft: ...)`:
not an error, the value is whole; the call held one game frame N us (Lua
and engine calls). Yield between slow steps to spread it; mods count it
on their row, never a strike.

## Tick mods

- `limit` `at most 4 mods run at once (...)`: `mod_stop` one first.
- `mod X is running: mod_stop it first (or opts.replace)`: a name runs
  once; `replace: true` stops it and loads the new text.
- `limit` `the agent's Lua memory is past half its cap`: stop a mod or
  close named sessions first.
- `limit` `session memory: ...` in a mod's `last_error`: it kept more than
  the session's soft cap (12 MiB by default; the hard cap is 16 MiB) alive.
  A strike: it restarts in a fresh session, and 3 turn it off. Keep less
  state between ticks (no growing tables).
- `mod: the mod defines no on_tick()`: the start failed, the mod is off;
  any error in its first second is the same (no restarts).
- `mod: <step> ran past its 10000 ms cap`: its text, `on_start()` or
  `on_stop()` never ended (a loop with no exit); a strike.
- `mod: sessions belong to the agent's tick mods`: a call into a `mod:`
  session; use `mod_list`, `mod_stop` or `rl.note` from the mod.
- `mod_list` `state: off` with `strikes: 3`: its `last_error` is the third
  error (`hang guard: ...`: `on_tick` ran half a second without a yield);
  fix the mod and `mod_start` it again (an off row gives way). A mod that stays `paused`: no game-thread tick (the tick
  is disarmed, or a loading screen); it resumes with the ticks.
- `on_stop_error`: `on_stop` failed, so its undo may not have run: check
  the values it restores. `no game tick: on_stop did not run`: the stop
  waited 5 s for a game tick; restore by hand. `out of time: on_stop did
  not finish`: the agent was stopping (a takeover or an unload).
