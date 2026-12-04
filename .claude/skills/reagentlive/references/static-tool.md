# IDA on live functions

Setup: [setup, IDA](../../../../docs/agents/setup.md#6-optional-ida-integration).
Loader behaviour (saves, workspaces, types, labels files): [IDA loader](../../../../docs/ida-loader.md).
Before the first `fetch` of a session run `python -I ida/ida_setup.py`
(read-only). `stale` or `missing`: run it again with `--install` yourself
and report what it wrote (`path_file`, `stub`, `msgpack`); it
touches only ReAgentLive's own files and installs `msgpack` into IDA's
Python only when no interpreter runs the client. Its `client` is proved by
a dry run: `fetch` needs no `python=` then. Ask the user first only when a `why` says a stub
was edited by hand: `--install` overwrites it. In an IDA session open since
an update, `rl.reload()` first.

## When

- Whole functions, decompiling, types, call graphs: IDA. One address, a
  constant, what points here: the code tools, no database.
- No analysed database of this build: the build's workspace (below).
- A full database of the same build: open it at `module` + `rva` and
  `rl.import_labels` the labels files (`export_labels` writes them).

## Modes

`ida_workspace` answers which database to open:

- **default (shared):** the build's own database, kept between sessions
  and grown by every agent. The first call for a build makes it: labels
  ported to the new build, every labelled function plus its callees
  saved and named. Use it for real work.
- **`fresh`:** a private, empty database in a temporary folder; nothing
  goes back. **Evaluations and blind runs always use it**, so they stay
  cold. Give `addr`, the first function.
- **`fresh` with `seed`:** private, but named from the host's labels.

## The IDA server may be shared by several agents

One IDA server serves you and your sub-agents. Its current database is
one setting for all of them, and an open with `set_current` changes it
for everyone. Python globals persist for the whole server, not per agent.

- Open with `set_current` false. Pass that `instance_id` to every
  `execute_python` and `close_database` call, never relying on the current database.
- Keep nothing in Python globals between calls: use each call's return value.
- Pass your `agent` token (from `ida_workspace`) to `rl.fetch`, `rl.name`
  and `rl.finish`.
- Every agent opening the same path shares one database, one call at a
  time. A name another agent gave stays: yours lands in a comment and the
  answer says `conflict`. Never rename it by hand.

## The loop

1. **Open the build's workspace:** `ida_workspace` (with `addr` when
   nothing is labelled yet), then IDA `open_database` on its `open`
   path. Report its `notices` (ported, seeded, a private fallback).
2. **Per hop, one call** (`import reagentlive_ida as rl`):
   `rl.fetch(addr, depth=1, decompile_dir=dir, grep=regex, agent=token)`;
   read its summary, open only the files it points to (`decompiled`: one
   `path` per function, a `.c` file, its `address` absolute and `rva` the
   number in a `fn_<rva>` name; nothing comes back inline); the next
   address comes from the pseudocode. Its bytes are the build's snapshot:
   pages no-access when it was copied fill in once the target can read
   them (`notices` say `filled in`); code patched at run time is not in it
   (`disasm` with `live` shows the live bytes). `depth` 0 for the function alone, 2 or 3
   only when the callees matter; `skipped` says what was left out. A
   `FetchError` carries the refusal: fix the call it names. A seeded
   function is there already: `rl.decompile_to` it.
3. **Name as you go:** `rl.name(addr, 'Class::Method', agent=token)`
   (it also types `this` when the save holds the class). Names are kept
   only through `rl.finish`.
4. **Finish:** `rl.finish(agent=token)` signs your names and writes the
   signed ones into the host's labels file (a fresh database: its own
   file). Report `unsigned_rows` (not written) and any `pending`.

- **A UFunction's exec is a thunk** that unpacks the parameters, not the
  body. Fetch it with callees: the loader names the body `Class::Method`
  (`bodies_named`). None named: the thunk reaches the body through the
  vtable (an indirect call through `[reg+N]`, reg loaded from `this`):
  slot N / 8 of the live object's table (`native.vtable`), `fetch` that
  address, `rl.name` it. A thunk save ending `walk end` is normal.
- A `JUMPOUT(addr)` or a cast `fn_<rva>(...)` left is code not saved:
  `fetch` it. A `switch` the helper could not size (`jumps_unread` with
  `window`) is built by IDA from the saved table bytes. A typed-pointer index (`p[27]`) is offset = index × size.
- `this->Field` comes from the layouts a save carries for the classes its
  labels name; for others `sdk_dump` with `types`, `closure` and
  `file`, then `rl.import_layouts` and `rl.apply_this`.

## Hygiene

- `close_database` closes a database for every agent on the server. A
  sub-agent leaves the shared workspace open; whoever started the agents
  closes it once all are done, plus any `fresh` one it no longer reads.
  Leaked workers pile up: list the open databases each work cycle.
- A store `busy` notice means a private copy was used: say so in the report.
