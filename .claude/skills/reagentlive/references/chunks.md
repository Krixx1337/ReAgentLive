# Chunks, yields and the hang guard

## Inputs

- Inputs go in `args` (`...` in the chunk), never spliced into the code:
  addresses as `"0x..."` text, refs as results print them
  (`ue:Actor@0x7ff6a1b2c3d0#123`).

## Ticks and yields

- A chunk runs on one tick, so what it reads is consistent, until it
  returns or yields. Its budget (`rl.budget_us()`: the 4 ms tick budget
  left) is soft; the time kills are the hang guard, 500 ms of Lua on one
  tick without a yield (time inside engine calls never counts), and the
  wall guard, 5 s on one tick with engine calls counted. It leaves
  the tick only at a yield point:
  `rl.yield()`, a posted op (`mem.search`, `mem.copy`, `mem.region`,
  `mem.regions`), or an `unreal.*` call. Every `unreal.*` entry point
  (`unreal.get`, `call_pure`, `unreal.find`, `rows`, ...) first moves to a fresh tick
  when under 1 ms of the budget is left (so `unreal.world()` then
  `unreal.pawn()`, or `field_find` then `functions`, fit one chunk), and
  the walks (`unreal.find`, `unreal.each`,
  `rows`, the scans) yield on the budget as they go and wait out ticks off
  the game thread, between objects or rows, never inside one value: one
  `get` path, an `entries` page or one row reads whole on one tick.
  Values read before and after a yield may be from different frames.
  Reads that must share a frame: `ue.*` and `mem.*` alone, or compare
  `rl.tick()` before and after.
- The library yields only inside its own calls, never in your code: a
  loop of your own holds the game's frame until it yields or reaches the
  hang guard.
- Call scans at the chunk's top level: inside a `gsub` callback, a
  `table.sort` comparator, a metamethod or a coroutine of your own they
  cannot yield, and run on without yielding (the hang guard still
  applies).
- A long loop of your own: `if rl.budget_us() < 1000 then rl.yield() end`
  every few dozen steps. The scans (the Unreal reference) are such loops
  already.
- **A region walk is `mem.regions`, never `mem.region` in a loop:** each
  `mem.region` costs its call a tick (hundreds of regions: hundreds of
  ticks). `mem.regions{from, to, max}` gives up to `max` (4096) regions a
  call; loop on its second value (`next`) until nil.
- Bulk engine-call or text work spreads across ticks the same way (the
  engine-calls reference has the cost).

## Scripts before chunks

- **A script before a chunk of your own:** `describe` with a word of the
  job (`chain`, `vtable`, `actors`, `snapshot`, `class`) lists the
  matching scripts, shipped and the project's, with their purpose. Each
  header says its `args`, what it returns, an example and `needs:`; run it
  with `file` and `args`.
- A file of your own (`file`) for anything over about 20 lines, reused,
  or likely to need fixing: edit it and rerun by path. A game-free one
  that proves useful belongs in the public repository's `lua/`, a game's in the
  project's script folder, each with the same header.
- A check that cannot run must fail, not pass: never `pcall` a read into
  a default that makes the check succeed.
