# Host names

A host can give ReAgentLive names the target hides or never had: display
names for raw reflected names, names for native members reflection does
not list, and labels files whose confirmed names the code tools show. The
host writes plain files in the formats below; how an agent uses the names
is in the skill.

## Config

In the host's `reagentlive.json` (the `--project` folder's, or the nearest
one above it), paths relative to that file:

```json
{"names": {"enabled": true, "map": "names.json", "native": "native-members.txt", "labels": ["labels.jsonl"]}}
```

`enabled` is required and switches all three. With `false` (a blind test)
nothing about names is sent or shown: no display names, no native members,
no `native_member` tool, no labels on code tools. `status` shows the files
in use, their entry counts and any bad lines. Files are read again when
they change.

## Names map

```json
{"names": {
  "_qkzvxwmpltrnhdbgf": "ControlRotation",
  "_abcd": {"name": "Speed?", "owner": "Pawn", "type": "FloatProperty", "size": 4},
  "_efgh": [{"name": "Armor", "owner": "Tank"}, {"name": "Shield", "owner": "Turret"}]
}}
```

Raw name to display name. A plain string names the raw name everywhere:
fields, functions, parameters, classes, objects. An entry with `owner`
(the declaring struct or function), `type` (the property type) or `size`
names only a member matching all of them, so a stale or ambiguous map
never mislabels. A trailing `?` marks an unconfirmed name.

Files keep raw names: `sdk_dump` rows add `readable` beside them, and
`assets_export` files add a `names` map, so a blind run's files and a
named run's compare. The agent loads the map once and keeps it for its life (`status`
`names.map` shows its size); a host without a map pays nothing.

## Native members

Names for state inside padding, one per line, `#` comments:

```text
Pawn 0x538 f64[3] Start 5f3a0000
Pawn 0x550 u8 Phase? 5f3a0000
```

`<Owner> <offset> <type>[n] <Name> <timestamp>`: the struct declaring the
reflected fields around it, the offset in the object, one
[typed layout](#typed-layouts) field, the name (`?`: unconfirmed), and the
image's PE timestamp (hex) when it was named. A later line for the same
owner and offset wins.

`get` and `unreal.fields` show them as `{native: true, ...}`. One that
overlaps a reflected field, ends past the class or does not parse shows
`refused`; one named under another timestamp shows `stale: true`. Scalars
and fixed arrays only. The `native_member` tool appends a line after
checking it against a live object.

## Typed layouts

`"u8 phase, pad 3, f32 duration, f64[3] start"`: fields in memory order,
each a type (`i8 u8 i16 u16 i32 u32 i64 u64 f32 f64 ptr`) with an optional
`[n]` and name, or `pad n` for a gap. Native members, `read` with `layout`,
and `native.decode` / `native.unpack` use it.

## Labels on code tools

Labels files ([format](ida-loader.md#labels-files)) name addresses in
`disasm`, `xrefs`, `touches`, `disp_scan` and `peek`. Only rows of the
running build whose `sig` is found in place count. On a new build, the
first code call ports each file once and says so in a notice.
