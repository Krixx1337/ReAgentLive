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

`enabled` is required and switches all three.
An optional `"targets": ["Game"]` lists the exe names (without `.exe`) the
names apply to; without it they serve every agent. With `false` (a blind test),
and for an agent the names do not serve, the client sends and shows none: no
display names, no native members, no `unreal.native_line` result, no labels
on code tools. An agent that loaded a names file anyway (written by an
earlier run) holds it, but every chunk call and every mod the client starts
turns its names off first. A mod the agent starts from its folder still
uses `names.txt` when the file is there: the DLL alone is the player's
product, so delete the file for a blind run of folder mods. `targets` shows
the counts under `names` for a live agent, also with names off
(`agent_rows`: the rows the agent holds; `file_rows`: its names file's rows
now, so a different count means re-inject; native members); bad lines are
reported there too. Files are read again when they change.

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
named run's compare.

The map reaches the target as one file beside its mods,
`~/.reagentlive/mods/<exe>/names.txt` (`REAGENTLIVE_HOME` moves it): the
host writes it from the map for each `targets` exe and for each agent the
names serve, replacing the file that is there. An agent loads it once, at its first call or mod, and keeps
it for its life, so chunks, mods a client starts and mods dropped in the
folder all see the same names. A changed map reaches a new agent
(re-inject). Ship the file with a mod and a player gets the names with no
host. No file: no names, nothing to pay.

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

`unreal.get` and `unreal.fields` show them as `{native: true, ...}`. One that
overlaps a reflected field, ends past the class or does not parse shows
`refused`; one named under another timestamp shows `stale: true`. Scalars
and fixed arrays only. `unreal.native_line(x, offset, 'type Name')` checks a new
member on x's class chain and returns `{line, owner, offset, type, name, timestamp}`;
append `line` to this file yourself: no tool writes it.

## Typed layouts

`"u8 phase, pad 3, f32 duration, f64[3] start"`: fields in memory order,
each a type (`i8 u8 i16 u16 i32 u32 i64 u64 f32 f64 ptr`) with an optional
`[n]` and name, or `pad n` for a gap. Native members, `mem.read` bytes decoded by
`native.decode` / `native.unpack` use it.

## Labels on code tools

Labels files ([format](ida-loader.md#labels-files)) name addresses in
`disasm`, `xrefs`, `touches`, `disp_scan` and `native.peek`. Only rows of the
running build whose `sig` is found in place count. On a new build, the
first code call ports each file once and says so in a notice.
