# Engine calls and writes

The safety rules (announce each change, `lua_write` only, the backstop,
`_left`, refusals, calls per tick) are in SKILL.md, Rules; this file holds
the detail.

## Calls

- `unreal.call_pure(x, fn, args)`: a const or pure native function, in
  `lua_read`; `unreal.call(x, fn, args)`: any function, Blueprint ones
  too, `lua_write` only. `x` an object; a class only for a static
  function (it runs on the default object); `args` by name or in order
  (`{a, b}`: by position when a parameter's name is obfuscated or
  unknown; an unknown name's refusal lists the inputs in order with
  their types); the outputs come back decoded.
- Inputs pack from scalars, enums, names, strings (`StrProperty`, UTF-8
  marshalled to UTF-16LE for the duration of the call), objects of the
  parameter's class, classes deriving from its MetaClass and plain structs;
  texts, arrays and maps are refused. A string output comes back as text
  (64K characters at most); the engine's own string assignment then frees
  its memory (`KismetStringLibrary.Left` called on it), so a target without
  that function refuses the call. Any other output that owns memory
  (array, text, map, set, weak handle, a struct holding one) is refused
  before the call: no engine call frees it.
- A result's `_left` names by-value inputs a Blueprint function left
  holding memory: each is one leaked value.
- A refusal names the check: off the class chain, a native interface
  function, a delegate, a Blueprint function in `call_pure`, the block
  size, an object of another class, an input the engine would trip on.
- `describe`'s or `targets`' `modules` saying `engine calls off: <why>` (the reason alone is
  `ue.layout().calls`): no `ue.call`, `call_pure` or `ue.text`, so no
  getter and no FText. Reads stay on, `ue.funcs`, `ue.params` and
  `unreal.functions` too, unless a layout group failed its own check
  (`ue.layout().groups`): that turns off only that group's ops. Read fields
  instead, and say which values need a call. Code that was no-access is
  checked again at most once a second, so calls can come on later: check
  `targets` again before you give up on them.
- A script that reads values both ways checks `ue.layout().calls` once,
  skips its getters when it is not `true`, and reports the reason once,
  not per row.

## Cost

Each engine call, a text conversion too, costs about 0.3 to 0.5 ms on the
game thread, so about six fit a tick: spread bulk text or call work across
ticks (`rl.yield()` on `rl.budget_us()`, the chunks reference).

## Writes

A reflected property write is `unreal.set(x, path, value)` in `lua_write`
(scalars, bools with bitmask preservation, enums, names, objects, classes
and plain structs); raw writes use `mem.write` (`describe` with `mem.write`
gives its arguments). Arrays of those elements: `unreal.set(x, 'Items',
{a, b})` (a Lua list, or an array a proxy read) replaces the content,
`unreal.add(x, path, v)` appends (the new count), `unreal.remove(x, path,
v)` drops every element equal to `v` and `unreal.remove(x, 'Items[3]')`
one by index, `unreal.unique(x, path)` drops repeats (each gives
`removed, count`). Past its capacity, `set` and `add` grow an object's own
array field: the engine copies the whole new content in (op
`ue.array_set`), sized by the engine's allocator, so many single `add`s
past capacity may copy as many times: `set` a long list once. An array inside a
struct or another container does not grow (the error says how much room
there is), nor where the game lacks `KismetArrayLibrary`'s
`SetArrayPropertyByName`. Structs owning memory only through arrays and
strings go through that copy too (an object's own field), each such
member given empty (left out, `{}`, `''`), and so do structs the engine
never destroys (an id wrapper; a new one's unreflected bytes are zero);
`add`, `remove` and `unique` send the existing elements again, so theirs
must be empty too, else refused. `set` of the whole list then drops every
element's arrays and strings (their contents lost): do it only when
that is meant. Other memory-owning elements (strings themselves,
`FText`, maps, a destroyed struct with an 8-aligned qword holding no
reflected byte) are refused, naming the member and why. The lookups before a write (names, objects by name) may yield;
the write itself runs on one tick;
a rewritten struct element keeps its unreflected bytes. Only reflected
members are checked: unreflected bytes (kept ones, or any given to
`ue.array_set` raw) are copied unchecked, as `mem.write` writes.

A known-slow engine call (a save) needs nothing: time inside engine
calls never counts against a budget or the hang guard. A loop of them
without a yield ends at the wall guard (5 s on one tick).

## Write traps

- Pass `expect` with the bytes you just read: heap memory is reused
  between a read and a write. Re-read the vtable right before writing to
  a heap object; the block can now be another type.
- Never write through a pointer chain: resolve it, read, then write that
  address with `expect`.
- A setter that refuses (authority, validation): native value objects
  often keep plain fields the game reads directly. Check the layout
  against the game's own getter right before writing.
- A value that snaps back within a tick is a copy (movement components
  keep prediction copies): find the source before writing again.
- Tables in data assets are often read again only on an event (an
  inventory change, an equip): ask for that event before judging a write.
- A write settles direction (does a multiplier shorten an action?), not
  a finished feature: compare with an untouched run, and put the value
  back afterwards.
