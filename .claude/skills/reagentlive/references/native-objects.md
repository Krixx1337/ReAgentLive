# Native objects

- `native.module`, `native.vtable`, `native.rtti` (MSVC class name and
  bases), `native.parts` (the tables inside an object), `native.string` and
  `native.chain` work on any host, core only (`lua/lib/native.lua`). Each
  takes an address, `"0x..."` text, or an object ref (or a row holding
  one) for that object's address.
- **What a few qwords hold** (a global or a field a static tool shows as
  `qword_...`): the `peek` tool (or `native.peek`; `unreal.peek` adds
  objects and name hints) gives each one kind: `object`, `module` (code or
  data, `label` with the host's labels), `heap` (its region), `value` or
  `unreadable`, in place of chaining `native.module`, `mem.region` and
  `unreal.owner` by hand. `name_hint` is only a hint: most small numbers
  decode to some name. Each new region costs a tick; `owner` (one table
  walk) names the object holding each heap pointer.
- Starter scripts: `lua/pointer_chain.lua`, `lua/vtable.lua`.
- The code behind a vtable entry or a pointer: the code-tools reference.
