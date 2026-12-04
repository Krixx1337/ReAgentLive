# Unreal gameplay systems and Blueprint logic

## What exists, what changed

- "What spawns when I do X?": `unreal.census{class = 'ActorComponent'}`
  before and after the action, compared in the session (`diff.values`).
  Pick a base class that keeps engine churn out. Objects living a tick or
  two fall between two censuses: sample them per tick in one chunk.
- "Which instance has state X?": `unreal.each` with the deciding fields; a
  getter per instance costs an engine call each (about six a tick).
- One asset's subobjects (a physics asset's bodies, one mesh's parts):
  `unreal.each` / `unreal.find` with `outer`, not the whole class.

## Gameplay tags

- "Does this actor have state X?" has three sources to cross-check: a
  native predicate on the actor (`unreal.functions`, filtered), the tag
  count getter on its ability or effect component, and the data that
  grants the tag.
- Tag text to index: `lua/ue/name_find.lua` with `args = {'<part>'}` lists the family
  (`ue.name` the other way). Tag counts have layers (total, effects,
  local, replicated): read each before concluding a tag is or isn't set;
  a direct count setter usually touches only the local layer.
- "Why can't I do X?": find the action's definition asset (`name_find.lua`
  on its name) and decode its blocking or required tag containers; then find
  which effect grants that tag.
- **From a native tag to the code using it.** Native tags are globals: a
  start-up function `lea`s the tag's text, registers it and stores the
  result (a name or tag struct) into a global; code that tests, adds or
  sends the tag loads that global. Try this before `touches` when the
  system raises tagged events or cues:
  1. `mem.search{text = '<Tag.Full.Name>'}` over the main module (a
     `name_find.lua` hit only proves the name is pooled, not where code
     names it); take a hit that starts the string.
  2. `xrefs` that address: a `lea` row whose `function` is the start-up
     initialiser (often one long function registering many tags).
  3. `disasm` around that row: after the registration call, a
     RIP-relative store (`mov [rip+…], …`) writes the tag's global;
     `lea rcx, [rip+…]` before the call can be the same global.
  4. `xrefs` the global (add `loose` when it returns little): `load`
     and `lea` rows are the consumers; `disasm` `whole` each.
  5. Check the global live: `mem.u32` at it is the tag's pooled name
     index; `ue.name(index)` must print the tag text.

## Attributes and effects

- "Why did my stat edit do nothing?": look for a gameplay-attribute
  system first. Decode a designer effect's modifier array (its default
  object) to see which attributes the game really multiplies;
  `lua/ue/name_find.lua` with `args = {'Attribute.'}` lists the family.
- A tag-to-float map on an effect or attribute component can be the
  attribute list. Attributes live per owner: a character's in its pawn's
  component; an item's own component may hold an empty map.

## Data, maps and enums

- A reflected map or set: `unreal.entries`. Cross-check keys against an
  engine getter and values against a second live instance.
- A byte field printing a number: `unreal.enum`. Obfuscated enum value
  names may be missing from the name pool; use a dump's headers if any.

## Replication on a client

- "It exists on the server, so why not here?": an actor reaches a client
  only while net relevant. Read the class default object:
  `bAlwaysRelevant`, `bOnlyRelevantToOwner`, `NetCullDistanceSquared`
  (cm²). A culled actor's slot in an owner's array reads null, not stale.
- Look for an always-relevant owner or proxy that carries position and
  side at any range. Server-only lists read empty on a client: not
  evidence of nothing. Other players' replicated state often sits in one
  component's array: one `unreal.each`, cheaper than a getter per actor.

## Native interfaces

- A native interface function cannot be called on the object (the stub
  calls a slot without adjusting `this`; the library refuses it). To read
  what it returns: `ue.interfaces(class)` gives the interface part's
  offset, `native.vtable(obj, {offset = off})` its slots; `disasm` the
  implementation. A trivial getter is a field read (`movss xmm0, [rcx+X];
  ret`): the value lives at object + part offset + X; read it.

## Blueprint logic

- **What a Blueprint function computes:** `bytecode` (statements with
  offsets, operands named); read the formula there, never from raw bytes.
  A native function has no bytecode. Check a design doc's formula the
  same way before trusting it.
- **Event graphs:** `bytecode` on `ExecuteUbergraph_<Class>` lists the
  events entering it; `entry` set to one event's offset decodes the
  statements that event reaches (no event list then); it must be a
  statement start, else `bytecode` fails naming the nearest ones. A `stopped` decode
  is sound up to the stop; read past it only around the offset it names.
- **Which Blueprints read a name or tag:** `unreal.refs{name = ...}`, then
  `bytecode` on each hit.
- **Which Blueprints read or write a property:** `unreal.refs{prop =
  'Owner.Prop'}`: `count` counts its other uses, `writes` the assignments
  to it (a lower bound: one passed by reference counts as a use). Then
  `bytecode` each hit with `match = 'Prop|Other'` (only matching statements
  and events); a statement's `from` lists the jumps entering it.
- **Which Blueprints call a function:** `unreal.refs{fn = ...}` (a ref,
  `Class:Fn`, or a bare name for every function of that name): `direct`
  counts calls on its address, `by_name` virtual calls by its name (any
  class's function of that name). `fn` may be a list: one walk, and each
  row's `matched` names the entries it calls. `refs{name}` never finds calls.
  Native callers: `xrefs` on its `exec_addr`.
- With an SDK dump, a function's `CallFunc_*` locals name every call it
  makes: grep the dump's parameter structs for a `CallFunc_*_ReturnValue`
  to list every Blueprint that makes one.
- **Anim graphs:** anim variables keep readable names: `lua/ue/class.lua` with a filter word on a linked
  anim layer, then `unreal.get` those paths. A `__CustomProperty_<Pin>_<GUID>`
  field feeds a node (often a Control Rig): `unreal.find` the GUID text for its
  `EvaluateGraphExposedInputs` function; `bytecode` it, then decode the
  uber graph at the `entry` offset it calls.
