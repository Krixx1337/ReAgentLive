# Code tools on snapshots

- `disasm`, `xrefs`, `touches`, `disp_scan`, `sig_check`, `sig_bytes`,
  `labels_sign`, `labels_port` and `labels_check` take the earlier version's arguments and
  answer the earlier version's keys (the internal design notes (not published)); the labels tools need
  `file`. How the helper runs them: the internal design notes (not published).
- They read a snapshot of each module they touch, copied once per build
  and then reused (the first call's `notices` say `snapshot of ... copied`).
  Code the game changed at run time (a hook, a protector's pages) is not
  in it: pass `live` `[["0x7ff6a1b2c3d0", 4096]]` to read those bytes
  from the target. `xrefs` reads the module's writable data live itself;
  its `kinds` counts every hit and `view {limit, cursor}` pages the rows
  (64 by default, `next_cursor`, `total_rows`).
- A function's native code: its exec address is `ue.params(fn).exec_addr`
  (`fn` from `unreal.functions(x)` or `ue.funcs(class)` rows); pass it as
  `disasm` `addr` (`whole` for the function). It needs only the layout's
  `function` group, not engine calls.
- An address in another module than the main one gets that module's
  snapshot too; bytes of a module no argument names read as unreadable. For
  `disasm` and `sig_bytes`, an explicit address outside every loaded module
  (unlinked or dynamically allocated code) automatically reads live bytes
  from the target when readable, with a notice saying so.
- A `disasm` stop `unreadable: page no-access in the target` is a page the
  target would not give when the snapshot was copied (packed or protected
  code): a notice names the `live` range that reads it now, which works
  once the page is readable there. `mem.region(addr)` shows its protection.
- A `snapshot: deadline` error happens before the code helper runs. Retry
  once at the same limits; a warm success does not erase the cold failure.
  Inspect the tool's error before treating an acceptance summary's zero
  instructions as evidence that the code is unreadable.
- **Exports for IDA:** `export_labels` (`python -m reagentlive export-labels --file PATH`)
  writes native `exec` thunks (`Class::execName`) and CDO vtables (`vtbl_Class`) into a
  labels JSONL file while preserving `user` names, globals, signatures and other builds.
  `export_layout` (`python -m reagentlive export-layout --file PATH [--closure N] TYPE...`)
  writes reflected classes, structs, own fields and enums for `reagentlive_ida.import_layouts`.
  Both write only the local file (never the target) and work in `--read-only` mode.
