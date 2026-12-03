# Hidden state and unreflected objects

## An unreflected object

- `lua/vtable.lua` on the address: its class and bases (RTTI), each slot's
  module and RVA, and the other tables inside it (secondary interface
  parts). A pointer path: `native.chain` names the hop that broke. What a
  slot does: `disasm` its address.
- What a subclass changes: `native.vtable` an instance and its base
  class's default object in one chunk; slots that differ are overrides,
  slots past the base's last are the virtuals it adds. Ask for the slots
  you need (`n`), not the whole table.

## Native state inside a reflected object

- **A block between reflected members** (a gap in `unreal.fields`
  offsets): read it as doubles, then floats (`string.unpack` over
  `ue.read(ref, offset, n)`). World positions show as doubles near live
  locations, sizes as round numbers matching a reflected extent, timers
  as small floats that grow between two reads.
- **Then the code:** a native function of the class (`ue.params(fn).exec_addr`)
  lies in its code; `touches` from there with the block's offsets ranks
  the functions using them; the writers are setup and tick. Name fields
  from the decompiled writers, not from values alone, then decode the
  whole block with one typed layout (`native.decode`:
  `"u8 phase, pad 3, f32 duration, f64[3] start"`), no hand slicing.
- **Keep a name you proved:** `unreal.native_line(x, offset, 'type Name')`
  checks it on x's class chain; append its `line` to the host's native members
  file yourself (`names.native`). `unreal.get` and `unreal.fields` then show it on that
  class as `{native: true}`. A `?` after the name marks it unconfirmed;
  `stale` means another build: check it again before trusting it.
- Values a Blueprint reads from obfuscated native fields are often
  written by native code from hidden state in padding: diff the class's
  whole range across the action and look for transient fields (zero
  before, moving, back to zero).
- **Where a native getter keeps its value:** sample the getter and the
  owner's raw bytes in the same tick, across ticks during the action, and
  keep offsets that match within a small error. One write mid-action
  (SKILL.md, Rules) then tells integrated state (it holds) from recomputed state
  (it jumps back).
- **Prove a decoded motion model:** sample the moving thing and the block
  in the same tick, test the model on every row (on the line between two
  stored points, progress equal to elapsed over duration), then predict
  the end state and keep sampling until it happens.
- Blueprint floats are doubles: an `f32` read of one returns the low half
  (0 for whole numbers). Read reflected values by path (`unreal.get`), not
  by an address and a guessed type.

## Containers and structs

- Containers reflection does not describe (native-only sets and maps,
  table storage): take the layout and stride from the code that walks
  them (or a static tool), read the allocation (`mem.copy` for a large
  one), and name FName keys with `ue.name`.
- An instanced struct array: resolve the script struct by name and match
  its type pointer; check the header, the entry and the pointed-to value
  in one chunk before relying on a saved data address.

## Narrowing and searching

- **Which bytes react to an action:** `S = diff.snap(addr, n)` in a named
  session; `diff.mem(S)` while nothing happens lists bytes that move on
  their own (noise: drop them); then the action, and `diff.mem(S)` again.
  Start the snap aligned and judge a span by the type the value really
  has. One diff is one moment: confirm a candidate by sampling it.
- **`mem.search` matches exact bytes:** a pattern is raw bytes
  (`string.pack('<f', 100)`, `'\x48\x8b\x05'`), never hex text and no
  wildcards; `text = 'Hello'` searches ASCII and UTF-16LE at once
  (`encoding`). Search while a moving value rests at a known value, or for
  the bytes a getter returned in the same chunk. Scope it (`from`/`to` of
  a module or region, `align`, `writable`). Who holds an object: search
  its address (`string.pack('<I8', addr)`, `align = 8`), then
  `unreal.owner` on the hits.
- **Read the whole result, not just `hits`:** `scanned`, `regions` and
  `not_resident` say what was searched (pages not resident are never read),
  `note` explains no hits, `skipped` counts hits in the agent's own image
  (`own = true` keeps them). `done = false` means `max` or `ms` (15 s)
  stopped it: `stopped` says which; pass `next` as `from` to go on. A
  whole-process search: narrow it first, or loop on `next`.
- **Which pages are resident** (a protector's lazily decrypted code, a
  buffer the game touched): `mem.resident(a, n)` gives runs of pages the
  working set holds, nothing faulted in. A resident page's `protect` is
  its page-table entry's now (per page: a written copy-on-write page reads
  `rw-`); `mem.region` gives the region's view.
- Heap hits that change between two searches a second apart are per-frame
  temporaries: never a place to read from later.
