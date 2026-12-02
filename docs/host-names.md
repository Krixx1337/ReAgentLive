# Host names

A host can give ReAgentLive names the target hides or never had: display
names for raw reflected names, names for native members reflection does
not list, and labels files whose confirmed names the code tools show.
ReAgentLive knows nothing about how names were hidden or recovered; the
host produces plain files in the formats below.

## Config

In the host's `reagentlive.json` (the `--project` folder's, or the nearest
one above it), one section, paths relative to that file:

```json
{"names": {"enabled": true, "map": "names.json", "native": "native-members.txt", "labels": ["labels.jsonl"]}}
```

`enabled` is required and covers all three. With `false` (a blind test)
nothing about names is sent or exposed anywhere: no display names, no native
members, no `native_member` tool, no labels on code tools. `status` shows
the files in use, their entry counts and any bad lines. Files are read
again when they change; a missing map names nothing until it exists.

## Names map

```json
{"names": {
  "_qkzvxwmpltrnhdbgf": "ControlRotation",
  "_abcd": {"name": "Speed?", "owner": "Pawn", "type": "FloatProperty", "size": 4},
  "_efgh": [{"name": "Armor", "owner": "Tank"}, {"name": "Shield", "owner": "Turret"}]
}}
```

Raw token to display name. A plain string names the token wherever it
appears: fields, functions, parameters, classes, objects. An entry with
`owner` (the declaring struct or function, raw or display), `type` (the
property type) or `size` names only a member that matches all of them, so
a stale or ambiguous map never mislabels; where nothing carries those (a
value map's keys) such an entry is not applied. A trailing `?` marks an
unconfirmed name.

- **Results:** a row's `name` shows the display name with `raw` beside it;
  other places (a value map's keys, `owner`, `class`) show the display
  name, and the document's `names` lists each display name shown with its
  raw one. An error's message and "did you mean" show display names.
  `sdk_dump` rows carry `readable` beside their own name and parameters'.
  `assets_export` files keep raw values and add `names` (raw to display)
  for the names they hold, so a blind run's files and a named run's
  compare.
- **Arguments and chunks:** every library function takes either name: a
  path step (`get`, `each`, `unreal.get`), a proxy field or function,
  `unreal.field`, a function to call and its arguments, a struct's
  members, class, owner and struct filters, path names and exact object
  names; the text of `find`, `field_find` and `name_find` also matches
  display names. The trailing `?` is optional, any case. Names built at
  run time work too.
- **Values in a chunk stay raw:** rows' `name` and `pairs` keys are raw
  names (a decoded struct also reads by display name).
  `unreal.display(raw)` gives the display name a raw one has everywhere,
  `unreal.raw(name)` the raw one a display name stands for; each returns
  its input when the map has no such plain entry.
- **Cost:** the map goes into the agent once and stays there for the
  agent's life, for every call, session and client (`status` `names.map`
  shows its `id` and `bytes`); a fresh agent's first call loads it, and
  says so in a notice. A host without a map pays nothing.

## Native members

Names for state inside padding, hand-owned by the host, one per line,
`#` comments:

```text
Pawn 0x538 f64[3] Start 5f3a0000
Pawn 0x550 u8 Phase? 5f3a0000
```

`<Owner> <offset> <type>[n] <Name> <timestamp>`: the struct declaring the
reflected fields around it, the member's offset in the object, one
[typed layout](#typed-layouts) field, its name (`?`: unconfirmed) and the
process image's PE timestamp when it was labelled (hex). A later line for
the same owner and offset replaces an earlier one.

`get` (every field, or a path ending at the member, `Start[1]` too) and
`unreal.fields` show each member of the class chain as `{native: true,
...}`. One that overlaps a reflected field, ends past the class size or
does not parse shows `refused` and no value; one labelled under another
image timestamp shows `stale: true` until it is labelled again. Scalars and
fixed arrays only. The `native_member` tool appends a line after checking
the member against a live object.

## Typed layouts

`"u8 phase, pad 3, f32 duration, f64[3] start"`: fields in memory order,
each a type (`i8 u8 i16 u16 i32 u32 i64 u64 f32 f64 ptr`) with an optional
`[n]` count and an optional name, or `pad n` for a gap. `read` with
`layout` and `native.decode(a, layout)` / `native.unpack(bytes, layout)`
decode one into `{name: value}`; an unnamed field shows under its offset
(`+0x10`). The same syntax types native members.

## Labels on code tools

The labels files' rows of the running build (module, image size and
timestamp) that carry a `sig` name the addresses `disasm`, `xrefs`,
`touches` and `disp_scan` show: `label` beside an `address`, `<key>_label`
beside any other. `peek` names a module row's value (`label`) and a
qword's own address (`address_label`), snapshotting a module only when a
file holds a signed row at one of them. A row counts only where `labels_check` finds its
signature in place; the first answer showing one checks the file once for
that build (a notice says so), and later calls reuse it. A user name wins
over a global one, and both over derived kinds.

A new build ports itself: the first code call that reads a module a file
holds signed rows of for other builds and none for this one runs
`labels_port` on the file once, under the file's lock, and a notice says
what was ported, missing and ambiguous. The build's IDA store manifest
([IDA loader](ida-loader.md#one-database-per-build)) records it, so no
later process ports that file to that build again; the port only adds
rows.
