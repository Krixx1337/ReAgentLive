# Code tools on snapshots

- Read each tool schema for its arguments and result keys. The labels tools
  need `file`.
- They read a snapshot of each module they touch, copied once per build
  and then reused (the first call's `notices` say `snapshot of ... copied`).
  Code the game changed at run time (a hook, a protector's pages) is not
  in it: pass `live` `[["0x7ff6a1b2c3d0", 4096]]` to read those bytes
  from the target. `xrefs` reads the module's writable data live itself;
  its `kinds` counts every hit and `view {limit, cursor}` pages the rows
  (64 by default, `next_cursor`, `total_rows`).
- A host with labels files names known addresses: `label` beside an
  `address`, `target_label` beside a call or jump target (signed names
  checked in place for this build only). A labelled function is already
  known: read it, don't rediscover it.
- A function's native code: its exec address is `ue.params(fn).exec_addr`
  (`fn` from `unreal.functions(x)` or `ue.funcs(class)` rows); pass it as
  `disasm` `addr` (`whole` for the function). It needs only the layout's
  `function` group, not engine calls.
- An address in another module than the main one gets that module's
  snapshot too; bytes of a module no argument names read as unreadable. For
  `disasm` and `sig_bytes`, an explicit address outside every loaded module
  (unlinked or dynamically allocated code) automatically reads live bytes
  from the target when readable, with a notice saying so. An RVA goes as
  `{module, rva}`, never as a bare number: the notice says when one reads
  like an RVA.
- A `disasm` stop `unreadable: page no-access in the target` is a
  no-access region (packed or protected code): it stays unreadable until
  the game itself runs code there, and `live` fails the same way until
  then. Read around it: callers and callees on readable pages, a script
  function's bytecode (`bytecode`), the data it uses. Such snapshot holes
  fill in by themselves once the target can read them (a notice says
  `filled in`); every address form (a number, `"0x..."`, `{module, rva}`,
  `{base, offset}`) works in `addr` and `live` alike.
- **An `xrefs` with no rows is not proof of none.** Its `holes` (also on
  `touches`, `disp_scan`, `vcalls` and the signature tools) says how much
  of what it scanned was unreadable and where: callers there are not seen
  until they fill in. Calls through a jump stub (pointers loaded into
  registers, then `jmp reg` or `jmp [mem]`; `endbr64` in front, or a
  `jmp rel32` wrapper reaching one) come back with `via` the stub, whose
  `shape` lists its steps; `thunks` counts the stubs seen, those reaching
  the target and those it could not resolve. A stub doing anything else, a
  target computed at run time, or a call through a register: `disasm` the
  suspect stub, then a static tool (`rl.fetch` and decompile).
- A `snapshot: deadline` error happens before the code helper runs. Retry
  once at the same limits; a warm success does not erase the cold failure.
  Inspect the tool's error before treating an acceptance summary's zero
  instructions as evidence that the code is unreadable.
- **Exports for IDA:** `export_labels` (`python -m reagentlive tool export_labels file=PATH`)
  writes native `exec` thunks (`Class::execName`) and CDO vtables (`vtbl_Class`) into a
  labels JSONL file while preserving `user` names, globals, signatures and other builds.
  `sdk_dump` writes every loaded class, struct and enum into the build's SDK file, which
  `reagentlive_ida.import_layouts` reads (unreal reference); with `types` (`python -m reagentlive tool sdk_dump
  file=PATH types='["A","B"]'`, `closure=N`) only those and their closure, no table walk.
  They write only the local file (never the target) and work in `--read-only` mode.

## Reading code well

- `disasm` with `whole` gives every instruction, the constants its loads
  read and its strings: read a formula there instead of reading each
  constant. `jumps` steps through a jump stub; an `import` names an API.
- `whole` from any address inside a function lists that function from
  its start (`inside`: the address you gave). With an exception-table
  entry that is the entry's exact start (`bounds` `pdata`), through the
  chained entries that follow on; `chunks` names far ones (cold code
  elsewhere): `view {cursor: start}` lists one. Without one (a
  leaf, or a packed image that leaves functions out) it is the analysed
  function whose blocks hold the address (`bounds` `analysis`): its end
  follows the control flow, so a tail jump ends it. `function.start_sure`
  says how its start was found: `exported`, `pointer` (a code pointer: a
  vtable entry, a callback), `called` (from two sites or more),
  `called_once` (one site: often a false hit), `prelude` or `listed` (an
  exception-table entry). An `unlisted` `xrefs` or `touches` row's
  `function.start_sure`, and a `vcalls` or `disp_scan` row's `start_sure`,
  say the same.
- `bounds` `unplaced`: no function could be placed there (no known start
  holds the address, or its code could not be analysed). The listing runs
  from your address with no `function`: it may start mid-function and its
  `size` is no function's; `save` refuses it. `xrefs` on the address (no
  rows: `near_starts`, call targets a few bytes off) finds a start.
- `function.coverage` `incomplete` (`coverage_why`): the analysis met a
  snapshot hole, so the function may be cut short there. Live bytes the
  call read do not fill it in.
- `start: true` says the address is a start you know otherwise, such as a
  vtable entry (`given`).
- `save` writes the whole function (it implies `whole`, takes no
  `count`); `save.callees` 0 to 3, 0 the function alone.
- `save` answers `tables` (each switch it saved: jump, table, target
  count) and `jumpouts_left` (jump targets of the function still unsaved).
- `jumps_unread` (`whole` and `save`): indirect jumps whose targets no
  switch table gives, so the control flow shown may miss branches there.
  `reason`: `no_table` (no table shape: an unknown switch encoding or a
  computed jump), `indirect_memory` (`jmp [reg+d]`: a vtable slot or a
  pointer in a struct), `table_in_hole` (the table is in a snapshot hole:
  may clear once holes fill), `table_read_failed`, `table_rejected` (read,
  but no case lands in code), `table_partial` (`dropped` cases land outside
  code). Imports and jump stubs are left out. None listed is no proof the
  flow is complete; for the rest, `save` and read it in IDA: a
  `no_table` entry with `window` had its table's bytes saved, so IDA sizes
  that switch itself.
- A listing past `max_chars` keeps the instructions that fit and gives
  `next_cursor`: the same call plus `view {cursor: next_cursor}` lists the
  rest, page by page; don't page by hand with `count`.
- Sizes, counts and offsets (`count`, `range`, `offsets`, `len`, `slot`,
  `view.cursor`, `unreal.peek` and `mem.read` offsets) take a number or `"0x..."` text.
- `touches` needs an address in a native function of the same class.
  Copies and constructors rank first when offsets are common: `access`
  `read` finds the code that consumes the block. `unlisted` rows are code
  outside the exception table, each the analysed function holding its
  uses; `start_sure` `none` is one use no known function holds. Confirm
  them with `disasm` `whole`. Rows page like `xrefs` (`view`, and
  `next_cursor` where `max_chars` cut the page).
- "Who writes field X": optimised code holds structs in rbp, which
  `touches` hides by default: name rbp in `bases`, or sweep with
  `disp_scan` (which keeps it). `bases` `["rcx"]` narrows to `this`.
- `disp_scan` matches reads, writes and `lea` (`access` `any`) unless
  `access` is `read` or `write`. `same_base` keeps functions (an
  exception-table entry, else the analysed function) that use every offset
  on one base register anywhere in the function (a hit no known function
  holds is left out); none found, its notice gives each offset's hits
  alone. A struct copied to another register counts as a second base: drop
  `same_base` then.
- Most code outside every exception-table entry (a packed image; the first
  notice says so): each hit is placed in its analysed function, so a
  common offset's `same_base` takes several pages, and a common offset
  hits thousands of places. Narrow to functions you know (`touches` near
  one), follow `xrefs` from a class or object pointer (its vtable, a global
  holding it), and for virtuals use `unreal.overrides` and `vcalls`.
- More than a page or two of `disp_scan`: loop over `next_cursor` in one
  script, never call after call.
- A native getter: its exec, then each `call`'s target is the next hop;
  one level at a time, decompile once one needs it (the static-tool
  reference).

## Where a virtual call lands

- Which slots a reflected class overrides against its super class:
  `unreal.overrides` (the Unreal reference), not a hand diff of two tables.

- **Who calls slot N of class X:** `vcalls` `{slot: N, vtable: table}`
  (the table: `native.vtable(cdo).table_addr`; `cdo` the class's default
  object). Every class's slot N matches, so read `rank`: `exact` (X's table
  loaded by `lea`), `method` (the caller is one of X's own virtuals calling
  through an object's table, often `this`), `virtual` (an object's table:
  any class), `unsure`, `other_table`. `slot_target` is X's function there.
  A `virtual` row is X's only if its receiver is an X: read the caller.
  Calls loading the slot into a register first (`mov rax, [rax+N]; call
  rax`, control-flow guard code) are not listed.
- `mov rax, [rcx]` then `call [rax+N]`: the receiver is often an interface
  part inside the object, not its first table. `native.parts` lists every
  part; slot = N / 8 of that part (`native.vtable(x, {offset = part, n =
  slot + 1})`). A slot that is `mov rax, [rcx]; jmp [rax+k]` forwards to
  another slot of the same part: follow `k`.

## Naming an unreflected system

Walk references one address at a time; check each answer first.

1. **A source-path or assert string → its function:** `mem.search{text =
   ...}` inside the module's range (ASCII and UTF-16), then `xrefs` the string's
   start: `lea` rows with a `function`. A string shared by several classes:
   read each. A hit inside a longer string (a prefix byte): no rows, but
   `starts_before` (and a notice) names the start the code uses: `xrefs` that.
2. **Function → the table slot holding it:** `xrefs` its start, kind
   `pointer`, no `function`. A stub between: `xrefs` the stub.
3. **Table → the constructor installing it:** `xrefs` the table start
   (`lea`, then a `store` into the object).
4. **Constructor → the global it fills:** `disasm` `whole` on its caller:
   a RIP-relative `store` after the call.
5. **Global → the functions returning it:** `xrefs` the global (`load`,
   `lea`); `mem.ptr` it for the live value.

No `function` and not `pointer`: likely chance bytes. A global the image
file shows as zero (names, singletons) is filled at start-up: read it
live. A printed `module` + `rva` is image base plus RVA in a static tool;
back, pass `{module, rva}` as any address.
