# Native objects

- `native.module`, `native.vtable`, `native.rtti` (MSVC class name and
  bases), `native.parts` (the tables inside an object), `native.string` and
  `native.chain` work on any host, core only (`scripts/lib/native.lua`).
- Starter scripts: `scripts/pointer_chain.lua`, `scripts/vtable.lua`.
- The code behind a vtable entry or a pointer: the code-tools reference.
