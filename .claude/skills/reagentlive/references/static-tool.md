# IDA on live functions

Setup: [setup, IDA](../../../../docs/agents/setup.md#6-optional-ida-integration).
Loader behaviour (saves, workspace, types, labels files): [IDA loader](../../../../docs/ida-loader.md).
Before the first `fetch` of a session run `python -I ida/ida_setup.py`
(read-only). `stale` or `missing`: run it again with `--install` yourself
and report what it wrote (`path_file`, `stub`, `removed`, `msgpack`); it
touches only ReAgentLive's own files and installs `msgpack` into IDA's
Python only when no interpreter runs the client. Its `client` is proved by
a dry run: `fetch` needs no `python=` then. Ask the user first only when a `why` says a stub
was edited by hand: `--install` overwrites it. In an IDA session open since
an update, `rl.reload()` first.

## When

- Whole functions, decompiling, types, call graphs: IDA. One address, a
  constant, what points here: the code tools, no database.
- No analysed database of this build, or not worth one (hours on a large
  image, again after every patch): one workspace database of saves.
- A full database of the same build: open it at `module` + `rva` and
  `rl.import_labels` the labels files (`export_labels` writes them).

## The loop

1. **Save the first function:** `disasm` with `whole` and `save` `{file,
   callees: 1}`, from the function's start, to an absolute path.
2. **Open that file in IDA** (the loader claims it): the workspace for the
   whole investigation, never one database per function.
   `rl.workspace(files)` brings the labels in (most rows land outside a
   save database: not a failure); `rl.decompile_to(starts, dir, grep)`
   gives the first save's pseudocode.
3. **Per hop, one call** (`import reagentlive_ida as rl`):
   `rl.fetch(addr, depth=1, decompile_dir=dir, grep=regex)`; read its
   summary, open only the files it points to; the next address comes
   from the pseudocode. `depth` 0 for the function alone, 2 or 3 only when
   the callees matter; `skipped` says what was left out. A `FetchError`
   carries the refusal: fix the call it names.
4. **Name as you go** (`rl.name(addr, 'Class::Method')` also types `this`
   when the save holds the class), then before closing `rl.finish(names_file)`:
   your names exported and signed, so they survive a patch. Report its
   `unsigned_rows`; then close the database.

- **A UFunction's exec is a thunk** that unpacks the parameters, not the
  body. Fetch it with callees: the loader names the body `Class::Method`
  (`bodies_named`). None named: the thunk reaches the body through the
  vtable (an indirect call through `[reg+N]`, reg loaded from `this`):
  slot N / 8 of the live object's table (`native.vtable`), `fetch` that
  address, `rl.name` it. A thunk save ending `walk end` is normal.
- A `JUMPOUT(addr)` or a cast `fn_<rva>(...)` left is code not saved:
  `fetch` it. A typed-pointer index (`p[27]`) is offset = index × size.
- `this->Field` comes from the layouts a save carries for the classes its
  labels name; for others `export_layout` with `closure`, then
  `rl.import_layouts` and `rl.apply_this`.

## Hygiene

- Each work cycle: list the open databases and close every headless one
  that is neither the workspace nor a reference; leaked workers pile up.
  Delete a stale database file before reopening a save of the same name.
- After the target updates: a new full database (RVAs move), then
  `labels_port` and import the labels again.
