# Unreal reads and scans

## The library

- `unreal.ref(x)` takes a ref, its printed text, an address, an exact
  name, or a row holding one as `ref` (an `unreal.find` or `unreal.each` row, an object
  field's `unreal.get` value); every `unreal.*` function takes the same.
  `unreal.addr(x)` gives the object's address as an integer: never parse
  it out of a ref's text. A `ue.*`
  primitive takes a ref, its text or a result's ref value, not a row: pass
  the row's `.ref` (`ue.info(row.ref)`).
- An exact name resolves to the first object of that name that is no
  `Package` (an asset's package shares its name); give a package path
  (`/Game/...`) for the package. A path name names one object: the
  outers' exact names joined by `.` or `:`
  (`/Script/Pkg.Default__Class`, `/Game/Dir/BP.BP_C`), as the SDK dump's
  `path` and `unreal.describe(x).path` write it (`Class:Fn` also names a
  function `Class` inherits); `unreal.find`'s and `unreal.each`'s
  `name`, `class` and `outer` take one too. A name found once is cached
  for the session and checked on each use. The first exact-name lookup
  builds the session's name index (one walk of the table, which yields);
  later names cost a few slot checks, and an object made since is found
  by a walk and joins it.
- **The game world:** `unreal.world()`, the game engine viewport's world.
  Two live `World` objects are common (a streamed level): don't take the
  first `find{class = 'World'}` row. From it, `unreal.player_controller()`,
  `unreal.pawn()`, `unreal.game_state()` and `unreal.game_mode()` give
  `ref, how`, or `nil, how` naming the step that failed.
- **Static functions:** `local S = unreal.statics('GameplayStatics')` is
  the class's proxy (below):
  `S.GetPlayerPawn{WorldContextObject = unreal.world(), PlayerIndex = 0}`.
- `unreal.fields` rows carry `class_name` (`struct_name`) beside an object
  (struct) property's `class` (`struct`) ref, also on an array's `inner`.
  A deep class lists every inherited field: `unreal.fields(x, {own =
  true})` (or `{depth = n}`) keeps the most derived struct's, and its second
  result `{left_out, from}` counts what was left out.
  When a target renames stock fields, `unreal.field(x, {name, owner, class,
  type, struct, array})` finds the field by name first, else the unique match
  declared by `owner`; `unreal.follow(x, {class, name, owner, getter})`
  follows it (preferring a pure engine getter when calls are on);
  `unreal.derives(x, name)` checks inheritance; `unreal.alive(x)` filters out
  dying or pending-kill objects (cheap: a flags read; it asks the engine
  once per held ref every 250 ms, and pending kill stays false). `diff.values(before, after)` and
  `diff.snap(addr, n)` / `diff.mem(snap)` diff decoded snapshots or raw bytes
  across an in-game action. `unreal.describe`,
  `unreal.type`, `unreal.fields`, `unreal.functions`, `unreal.find`,
  `unreal.each`, `unreal.get`, `unreal.entries`, `unreal.decode`:
  `describe('unreal')` lists them with their signatures, from the file
  headers in `lua/lib/ue/`, which say what each returns.
- Primitives for what the library lacks: `ue.objects` (integer arrays of
  a table range), `ue.info`, `ue.read(ref, offset, n)`, `ue.props`,
  `ue.super`, `ue.funcs`, `ue.params`, `ue.enum`, `ue.script`,
  `ue.interfaces`, `ue.name`, `ue.names`, `ue.text`.
- **Which class has a field** (about health, of class Y, a float, a
  struct X): `unreal.field_find{text, type, class, owner, struct}`, every
  class and struct's own fields, all filters ANDed, any case; on obfuscated
  names filter by `type`, `class` or `struct`. With the host's names on,
  `text` also matches display names and `class`, `owner`, `struct` take
  them. `struct` finds fields holding that struct; a struct's own fields
  are `owner` (a `note` says so). A page of `max` (200) rows
  gives `after` (its second value): pass it back. A full walk spans many
  ticks.
- **The SDK file:** `sdk_dump` (CLI `tool sdk_dump`) writes every loaded class,
  struct and enum with its own fields to `<home>/sdk/<build key>.jsonl`
  (layout rows plus `path`; IDA's `import_layouts` reads it). Dump once in
  a match, then grep the file before spending live calls. A type missing
  from it may just not be loaded: ask the live game, then dump again (a
  re-run merges). `types` reads only those names (no table walk, no
  globals row; `closure` adds their super chains and the types and enums
  their fields name, N steps; `missing` lists names not found). `file` (CLI
  `--file`) writes a fresh file from this call alone instead, never merged,
  the build's file untouched (`merged: false`). Each class's own functions are `"kind":"function"` rows
  (`<type path>:<name>`): flags, `exec` (the native entry's RVA),
  `parms_size`, `return_offset` and `params` (name, type, offset, size,
  CPF flags, held types); `functions=false` skips them. Its first row,
  `"kind":"globals"`, holds GObjects (the chunked object array, 0x10 into
  `FUObjectArray`), GNames, GWorld, GEngine and ProcessEvent (with its
  vtable slot) as RVAs, or why one is `ambiguous` or `not_found`, and
  EngineVersion (`unreal.engine_version()`: `5.3.2-29314046+++UE5+Release-5.3`).
- **Assets to files:** `assets_export` (CLI `tool assets_export classes='["X"]'`) writes each
  live object of some classes (`CurveFloat`, `DataTable`, `CurveTable`,
  `Texture2D`...) to `<home>/assets/<build key>/<Class>/<path>.json`
  (non-zero values, a table's rows) with an `index.json`, at most 2000 a call (`match`
  narrows). Use it instead of a chunk looping `unreal.get` over many
  objects; grep the files, or diff two builds' folders. A class asked
  again replaces its folder; the result is counts and failures, never the
  data.
- **Read rows of a DataTable:** its rows are no reflected field (`unreal.get`
  shows only `RowMap`'s count): `unreal.rows(table, {n, first, fields,
  match, nonzero})` in `lua_read` returns a page of `{name, row}` rows (32
  by default), then `next` and `info` (`local rows, next, info =
  unreal.rows(t)`); pass `next` back as `first`. A page may span ticks (rows with FText
  cost milliseconds each). A refusal naming `RowMap` means the table's
  native map is not where the stock layout has it: don't read it by hand
  at a guessed offset.
- **A CurveTable's curves:** `unreal.rows(table, {n, first, match})` too:
  each row `{curve, keys = {{time, value, interp?}}, interp?, default?,
  pre_extrap, post_extrap}` (`SimpleCurve`: one `interp` for the curve;
  `RichCurve`: each key's, tangents on cubic keys). `unreal.get` shows its first
  16 rows under `RowMap`.
- **List an enum:** `unreal.enum('EName')` gives every `{name, value}`;
  a field's enum value already reads `{value, name}`.
- `unreal.functions` lists a class chain's functions (`exec_addr`: the
  native entry), then its native interfaces' (`interface = true`); those
  cannot be called on the object: call the class's own implementation.
  `{own = true}` (or `{depth = n}`) keeps the most derived class's, as
  `unreal.fields` does. A native function's `exec_addr` is its script
  thunk (`exec<Name>`), which unpacks the frame and calls the
  implementation: `disasm` the thunk and follow that call to read the real
  code (a small one may be inlined in the thunk).
- **An object's interfaces:** `unreal.interfaces(x)` gives each interface
  its class chain implements: `interface`, `class`, `owner`, `offset`
  (`PointerOffset`) and, on an object, `vtable` (with `module`, `rva`), the
  interface part's virtual table: `disasm` its entries instead of scanning
  for interface tables. `unreal.get` on a function object (no
  path) gives its flags, exec RVA and params, out and return marked.
- **Which virtuals a class overrides:** `unreal.overrides(class)` compares
  its default object's virtual table with its super class's and gives the
  differing slots with both RVAs (`disasm` each), `max` (64) at most
  (`more` true, `next_first` the slot to pass as `first`; `differ` counts
  them all). `slots = {292, 293}` answers those slots alone (`same`: not
  overridden); `length` bounds the table, not the rows. A Blueprint
  class shares its native parent's table: ask about that one. With no
  RTTI each table ends at the next table some default object holds
  (`stop: "next_table"`, trustworthy) or at its first entry that is no
  code (`"not_code"`, a guess: a `note` says so, and rows past the real
  end belong to the next table); bound it with `length`. A class's table is
  never shorter than its super's: a `note` flags one that reads so.

## Proxies

`unreal.obj(x)` (x as `unreal.ref` takes it) reads like the SDK:

```lua
local pawn = unreal.obj(unreal.pawn())   -- nil from pawn() raises with its how
local loc = pawn.RootComponent:K2_GetComponentLocation()
return {hp = pawn.Health, x = loc.X, team = pawn.PlayerState.TeamId}
```

- A field or function the object lacks raises with the closest names:
  never nil.
- Object fields read as proxies (`false` for none); structs as frozen
  copies (`loc.X = 1` raises: `unreal.set` the whole struct, lua_write);
  arrays, sets and maps as `unreal.get` shapes them (`{count, rows, next?}`),
  frozen: not a list, so `#a` and `a[1]` raise (use `a.count`,
  `a.rows[i]`); 16 elements (every one: `unreal.array_bytes(pawn,
  'Field')`, raw bytes in one read, 8 MiB at most; decoded: `unreal.entries(pawn, 'Field', first, n)`;
  `n` pages that container only: containers nested in its rows keep 16
  unless its fifth argument gives `{elements}`; or read a nested one by
  its path, `'Field[3].Inner'`). A Blueprint's uber graph locals (DoOnce
  and gate flags) read through its frame: `'UberGraphFrame.<local>'`.
  A copy's missing member raises too; `next`, `truncated`, `from`, `address`,
  `error` and a soft reference's `object` (none loaded) and `mismatch` read
  nil when absent.
- A Blueprint struct member (`Skill_2_<32 hex>`) also answers to its short
  name (`b.Skill`, `unreal.field`, `unreal.get` paths, `unreal.set` and call
  struct keys); two with one short name raise, listing only those. Values
  keep the raw keys.
- `p:Fn{Name = value}`: every input by name, none left out; a world
  context is never filled in, so pass `unreal.world()`. It returns the
  return value, then a table of the outputs when there are any. Pure or
  const natives run as `call_pure`; anything else needs lua_write.
- Warm, a number field reads in about 1.5 us, an object field in about
  4 us, a struct or array copy in 12-15 us; an engine call costs far more
  (the tick mods reference has the numbers).
- Reads are live, never cached, and never split: a read or call runs on
  one tick. Before it, a type or
  function met first and a name or object-name input (`Tag = 'Hero'`) are
  looked up, which may yield; `unreal.obj` by name may too (a table walk).
- `unreal.ref(p)` gives the ref for `ue.*` primitives; every `unreal.*`
  takes a proxy. A result shows a proxy as its ref (a map key: its text),
  a copy as its data.

## Values

- `unreal.get` takes an instance: on a class or struct it refuses and names where
  the values are (its instances; a class's default object by path and
  address, for the next `unreal.get`). Enums read
  `{value, name}`. `nonzero` leaves out zero fields of every kind, at
  every struct level: empty containers, all-zero raw bytes (an unbound
  delegate) and structs whose members are all zero; array elements stay.
- An `unreal.find` or `unreal.each` answer with a `note` applied a filter only in part
  (a layout group off): say so before trusting the rows.
- An InstancedStruct reads `{struct, value}`; a path steps into the
  payload (`Items[2].value.Field` or `Items[2].Field`).
- A soft pointer's `object` is the loaded object its `path` names; a
  `mismatch` means the cached weak part names another object (stale or
  reused): the asset is not resolved, find it by its path.
- FText values read as their display string (`ue.text(x, offset)`, read
  where the text lives when it runs; through the engine's
  `Conv_TextToString` on the game thread); `{text = false, error}` when the
  engine cannot make one. Each conversion costs as an engine call does
  (the engine-calls reference).

## What an obfuscated field means

**Display names first:** with a host's names on, use them
([optional host names](../SKILL.md#optional-host-names)). Names off (a
blind test): work from the clues below.

Values and curve names only suggest it (two sizes read like ranges; a
bool's value says nothing): find the code that reads it.

1. Cheap clues first: neighbour fields with readable names, the field's
   type and the class, struct or enum it holds, curve and asset names in
   its value, its owner's `path` in the SDK dump.
2. Its readers: the owner class's functions (`unreal.functions`), each
   native one's `ue.params(fn).exec_addr`; `touches` from one of them with
   the field's offset (`access` `read`) ranks the functions near the
   class's code that use it. `disp_scan` sweeps the whole module (reads,
   writes and `lea` unless `access` says), so a common offset hits
   unrelated code: narrow it with `bases`, `same_base` or a second offset
   of the same block (the code-tools reference).
3. Read each hit (`disasm` `whole`, or decompile: the static-tool
   reference): the branch or formula using the field names it. A
   Blueprint function's reads are in its bytecode (`bytecode`, `match` the
   field's name).

**A public counterpart:** many scrambled classes are a known public system
(an engine plugin, a sample project, a widely used framework) under
renamed fields. When the class, its module (`path`), super class,
readable function names or asset names match one and you have that
class's public header (the user's engine source, a sample project they
have, its documentation), pair fields in declaration order: reflection keeps the
`UPROPERTY` order, so the k-th reflected field is the k-th declared one.
Check each pair's type, held class or struct and size, and that offsets
step as the header's members would; a mismatch, an extra field (the game
added it) or a different engine version breaks the pairing from there on:
mark those names inferred and confirm them with the readers above.

## Scans

Every scan and walk (`unreal.find`, `unreal.each` and the scans below) takes one
options table and returns its rows (a list) first, then `more` (true when
`max` cut them) or the cursor to pass back, then a summary or note (`route` answers one table):
`local rows, more, note = unreal.find{...}`; a chunk returning the call itself
answers a list of those values, so return `{rows = rows, more = more}`.
In a
chunk `r.rows` on the list raises saying so (`r[1]` is the first row).
`unreal.get` with `nonzero` on an object with no non-zero fields (a package)
answers an empty table: not a miss.

Scans span ticks and finish across a loading screen: `unreal.census`
(instances per class), `unreal.field_find` (fields by name, type or held
class), `unreal.name_find` (pooled names, with a cursor),
`unreal.refs` (functions whose bytecode uses a name, `refs{name}`, or
calls a function, `refs{fn}`, or reads and writes a property,
`refs{prop = 'Owner.Prop'}`; offsets are `+0x..` as `bytecode` prints them;
no rows only means no script bytecode does,
as its summary's `note` says), `unreal.owner` (the
object holding an address), `unreal.route` (reference chains to an
object), `unreal.exec_entries` (native functions' entries).
The headers in `lua/lib/ue/` (`scans.lua`, `route.lua`, `fields.lua`, `sdk.lua`) say what each returns.
`name_find` can return binary junk beside real names: skip rows with
control characters and confirm an index with `ue.name`.
