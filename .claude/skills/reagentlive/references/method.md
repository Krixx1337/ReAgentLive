# Method: an investigation, step by step

## The steps

1. **Question first.** Write the runtime question ("which field drops when
   the player fires?") and what would answer it. Read what the project
   already records.
2. **Locate.** `unreal.find` with `class` (a parent class works); add name text
   to narrow. Name text matches anywhere: short text floods the page, so
   use a distinctive suffix or a class. "What exists in this world?":
   `unreal.census{class = 'Actor'}` before guessing class names; zero live
   instances means a lead cannot be tested now.
3. **Navigate.** `unreal.get` an owner and follow the refs it prints instead of
   computing offsets. Where a class's instances live: walk one instance's
   outer chain (`unreal.describe`), `unreal.get` each outer with `nonzero` for
   container fields, then `unreal.route{target = ref, from =
   unreal.world()}` (or another root). `mem.search` for
   its address only when that fails, then `unreal.owner` on the hits.
4. **Decode.** Readable names on obfuscated fields are hints: trust
   offsets, sizes and types.
5. **Observe change.** `diff.values` of two `unreal.get`s around an action,
   `lua/ue/snapshot.lua`, or `diff.snap`/`diff.mem` for raw bytes. No
   changed rows usually means the wrong object (a position lives on a
   scene component, not the pawn). An action that resets at once (a jump,
   a shot) is back before a later read: read while the state is held, or
   sample each tick in one chunk (`rl.yield()` loop, `rl.emit` rows).
6. **Cross-check** with a second, independent source (an asset's value vs
   measured behaviour, a computed point vs a bone transform). One source
   is a hypothesis.

## Pitfalls

- **Refs go stale.** Respawns and level loads replace objects: find them
  again. A raw `mem.read` of an old address still returns bytes (it checks
  memory, not identity); a ref checks identity (`stale_ref`).
- **A default object is a template, not the running value.** Tuning read
  on `Default__<Class>` can be overridden at run time (remote or config
  settings applied to instances): compare it with live instances (`unreal.each`)
  before calling a value the game's.
- **UI names differ from internal names.** Map through item tags or
  definition assets, not by guessing.
- **The visible thing may be another system** than the value you read:
  ask (or check) what exactly moves before calling a finding the cause.
- **A gap that shrinks by a fixed fraction per sample** is an interp
  toward a target, not a slow rate.
- **Settings confound readings.** Mod or host features that touch what you
  measure change it: check they are off before blaming the game.
- **Needing the user:** give exact steps and one word to reply ("ready");
  a chunk that waits on ticks for the action expires if started before
  they read it. Behaviour that needs a second player cannot be observed
  alone: verify on the local character and say what stays unmeasured.

## Efficiency

- **Fewer tool calls beat faster ones:** one chunk returns everything the
  next decision needs; one `unreal.each` with every column, not a call per
  object.
- Never `unreal.find`, `unreal.each` or `census` a whole class unfiltered: narrow by
  class, `outer` (one asset's subobjects), a `where` test or `max`. Name
  text without a class walks the whole table.
- `unreal.route` with a big `budget` takes seconds: start low, and `unreal.get`
  the route before relying on it.
- **Subagents:** each gets its own question, the literal refs it starts
  from and a distinct session; writes and arming stay with the lead. Run
  a `census` once and share its rows: every call scans again.
