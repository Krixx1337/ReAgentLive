# Results and sessions

## Reading a result

- Every tool answers one JSON document. `status` (spanned ticks, held a
  tick past the budget, cut to a digest), `notices` and `error` come
  first when present; then the value: a map's own keys, else `result`.
  A cut value is `digest`: its `shape`, the first `rows`, and `more`, how
  to get the rest (a session's `last`, or the tool's own `view`).

## Shaping

- Return what you need, shaped: a table of the few fields asked, not whole
  objects. `shape.fields`, `shape.nonzero`, `shape.elements`,
  `shape.limit` and `shape.where` cut a value inside the chunk
  (`lua/lib/shape.lua`).
- Addresses and RVAs go under keys named `a`, `addr`, `address`, `ptr`,
  `pointer`, `base`, `vtable`, `vt` or `rva`, or ending in `_addr`,
  `_address`, `_ptr`, `_pointer`, `_vtable`, `_rva` or `_base` (`pe_rva`),
  or a list under `hits` (`mem.search`'s): they print as hex; elsewhere
  they are decimals.

- To hand a ref to another tool, return it, or put `tostring(ref)` in a
  string: both print `ue:Class@0x...#index`, which every tool takes.

## Sessions and `last`

- Omit `session` for a one-off. Name one to keep globals (helpers, refs)
  and `last`, the previous call's whole value, between calls. Parallel
  subagents use distinct session names.
- A cut result (a digest, `truncated`) is whole in `last`: refine it with
  another chunk in the same session (`return #last`, a filter, a sort)
  instead of paging it into context. `last` is the session's latest call,
  whatever the tool: a parallel call in that session replaces it, so a
  refinement reads nil. Refine in order, or keep the value in a global. `describe` with `session` lists its
  globals and leaves `last` alone.
- `close` ends a session; a new agent's takeover or a dropped connection ends them all
  (the next call's notice says so).
