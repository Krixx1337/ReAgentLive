# IDA loader

A loader stub in IDA's loaders folder, calling the `reagentlive_ida`
package from `ida/`, opens what `disasm`'s `save` wrote as a small x64
database, so IDA decompiles those functions without analysing the whole
image. One database per target build, shared by every agent and kept
across sessions, grows through every investigation: `fetch(addr)` saves an
address live, adds it and decompiles it in one call.
Names travel both ways through labels files. The package's docstrings give
every argument and return key; how an agent uses it: the skill's
static-tool reference.

## Install and check

- **Set it up once:** [setup, IDA](agents/setup.md#6-optional-ida-integration).
  `ida/ida_setup.py --install` writes a path file into the site-packages of
  IDA's Python (`--python <exe>` for another), so IDA imports the package
  from the checkout or bundle, and copies the stub into IDA's user loaders
  folder (`--loaders <dir>` for another), removing older ReAgentLive loaders
  there. IDA's headless library reads the same folder and Python, so an
  automated session opens saves too. Run it again after switching IDA's
  Python.
- **Is it set up?** `ida/ida_setup.py` without `--install` only reads: it
  prints where IDA's Python imports the package from, the loaders found,
  `why` and `state`: `current`, `stale` (an older or edited loader, or the
  package from another folder) or `missing`; the exit code is 0, 1 or 2 to
  match. A stub that is not current says `edited`: true when it matches no
  stub version ReAgentLive shipped (`SHIPPED` in the script), so `--install`
  would overwrite someone's edits. `client` proves `fetch` can run the
  Python client, by a dry run of the same command: `mode` `direct` (IDA's
  Python has `msgpack`), `subprocess` (`python`: the interpreter `fetch`
  picks by itself) or null (`state` is then not `current`; `--install`
  installs `msgpack` into IDA's Python). `store` is true when IDA's Python
  reaches `reagentlive.ida_store` in the checkout's or bundle's `python/`
  folder, which shared workspaces need (else `stale`).
- **Nothing to copy after an update:** IDA runs the package where it was
  set up from. A running IDA session keeps what it imported: `rl.reload()`
  loads it again, or restart IDA. Code older than a save refuses it at the
  first row kind it does not know, so a save never loads with its chunks or
  names silently missing.
- **Which target:** `fetch` and `finish` run the ReAgentLive Python client:
  the workspace `configure(project)` selected, else `prefix=`/`pid=` (or
  `REAGENTLIVE_PREFIX`, `REAGENTLIVE_PID`). The client runs in IDA's Python
  when it has `msgpack`; else in the first interpreter on the machine that
  runs it (`REAGENTLIVE_PYTHON`, the `py` launcher's list, `python` on
  PATH), checked once by a dry run. The child runs with `-E -P` and no
  `PYTHON*` variables (IDA's `PYTHONHOME` would break another version), and
  reaches a checkout's client through a bootstrap, not `PYTHONPATH`.
  `python=<exe>` (or a whole argv list) pins one; `rl.client_python()` says
  which runs.

## Opening a save

A save is JSON lines, one row kind per line (`function`, `chunk`, `code`,
`data`, `name`, `layout`); the loader is its contract. Open the saved file
in IDA. The loader claims it by its first line (a `function` row), not by
its extension, and builds an x64 database (Visual
C++, so the decompiler uses the Windows calling convention): one segment per
run of saved bytes at its live address (overlapping rows must agree byte for
byte, else the file is refused), each function with its chunks attached as
function tails, the file's names, its `layout` rows as local types and
`Class *this` on the methods they belong to once auto-analysis ends (the
decompiler is not there while loading), and one-byte `STUB` segments for
names outside the saved bytes so the decompiler shows `fn_6fa0aa0(...)` or a
label instead of a bare address. A UFunction's exec thunk
(`Class::execMethod`) also names the native function it calls
`Class::Method`: the one call whose first argument is the thunk's own first
parameter.

Writable globals are not saved (their values change). The `rva`s cross back
to a full database of the same build. The loader ran when functions are named
`fn_<rva>` (or their labels) and carry a `reagentlive: <module>+<rva>`
comment; a database with one segment at 0 came from IDA's own binary loader
(the loader is missing or failed: its warning says why).

## The workspace database

`add_saved(<path>)`, on an open database, adds another save of the same
build, so one workspace database grows through a whole investigation: open
the first save, `add_saved` (or `fetch`) every later one. Bytes the database
already holds must match the new save byte for byte (one build has one set
of bytes). New runs join the segments they touch, so a function never ends
at a segment's edge, and stubs are replaced by the code that arrives. Names
you gave and comments already there stay. A function it could not type yet
waits for the next `add_saved`. It raises `SaveError` instead of loading
less than the file holds: a file it cannot parse, another build, a
differing byte, or a saved function start left without bytes.

### One database per build

The client's `ida_workspace` (MCP tool, CLI `ida-workspace`) answers which
database to open; `reagentlive.ida_store` holds the layout:

```text
<home>/ida/<build key>/workspace.rlsave      the seed save the database was made from
                       workspace.rlsave.i64  the shared database
                       saves/NNNN-*.jsonl    every save fetch added since
                       labels.jsonl          the host's rows of the build when it was made
                       manifest.json         build, mode, prefix, host labels files, seeded, ports
```

The build key is the snapshots' (`<module>-<timestamp>-<image size>`).
The first call for a build makes the store under the store's lock: the
host's labels ported to the build when they hold none of it, then every
function they name in it (user and exec rows, 64 at most, two minutes at
most) saved live with one level of callees into the seed, named by the
loader. Later calls answer the same path. Without a target, `save` (a save
file of the build) becomes the seed alone and the answer says nothing was
ported or seeded. `fresh` makes the same shape in a private temporary
folder: cold (no labels, no port) unless `seed`; nothing it gathers reaches
the shared store or the host's labels file.

Every agent that opens the store's path attaches to the same IDA worker,
which runs one call at a time: that is the database's only lock. The files
around it take a short OS file lock (released if its holder dies): adding a
save, the manifest, merging names into a labels file (`<home>/ida/.locks/`).
A lock not taken within 30 seconds falls back to a private copy and says
so: a private store from `ida_workspace`, a save kept outside the store by
`fetch`, signed names left `pending` by `finish`. In a store, `fetch`,
`name` and `workspace` save the database to disk after each change, so a
crashed worker loses little.

### Start and finish

`workspace(files=None)` imports labels into an open database: `files`, or
the labels files recorded on it or its store. `name(target, new_name,
agent=None)` names a function as yours; in a shared database a user-given
name that differs and that this `agent` did not give stays, yours goes into
a comment beside it, and the answer carries `conflict` (no `agent`: every
existing user-given name is another's). Who named what lives in the
database, never in the package's module state, which every agent on one
IDA server shares.
`finish(names_file=None, timeout=300, *, prefix=None, pid=None, python=None, agent=None)`
ends it: your names (with `agent`, only those `name` recorded for it) go
into a private file, `labels-sign` signs them there (it reads the target
snapshot and writes only that file), and only the signed rows are merged
into `names_file` under its file lock; a name that does not sign is listed
in `unsigned_rows`, not written. `names_file` defaults to a shared store's
first host labels file, a fresh store's own `names.jsonl`, else the names
file recorded on the database.

## From an address to pseudocode in one call

`fetch(addrs, callees=True, depth=1, decompile_dir=None, grep=None, timeout=120, *, prefix=None, pid=None, python=None, labels=None, full=False, agent=None)`,
on an open save database, is the whole loop: it runs `disasm` with `whole`
and `save` for each address, `add_saved`s each file (types and `this`
included), and with `decompile_dir` runs `decompile_to` over every saved
function. It answers compactly: the saved functions, `counts` of what was
skipped, added, joined, cut and replaced, the types, which client ran;
`full=True` adds the lists; in a store also `stored` (saves copied into it);
`notices` carries the code tools' notices (a snapshot copied, its holes
filled in) and a store's. A store's prefix and first host labels file are its
defaults. A refusal raises `FetchError` before anything loads; a file that
does not load raises `SaveError`.

```python
import reagentlive_ida as rl
out = rl.fetch(0x140001000, depth=2, decompile_dir='<dir>', grep=r'this->\w+', agent=token)
rl.name(0x140001200, 'Class::Method', agent=token)
rl.finish(agent=token)                                 # signed names into the host's labels file
```

An IDA bridge with Python can do this from an automated session: once set
up, a plain import finds the package in any database, a reopened one
included (IDA runs no loader there).

`decompile_to(targets, out_dir, grep=None)` writes one `<name>.c` per
function (an address inside a function means that function) and returns one
summary per function: `address` (absolute, as the database lies) and `rva`
(the number a made-up `fn_<rva>` name or file carries), with `grep` matches. Read the summary first and open
only the files it points to. The pseudocode already shows the saved
constants' values.

Close a database outside a store once read, and before opening a new save
under the same name delete the database files beside it; a store's database
stays. `export_names` and `import_labels`
without a path open a file dialog, which hangs a headless session
(`workspace` and `finish` never ask).

## Types

`import_layouts(<file>)` turns an `export-layout` file
(`python -m reagentlive export-layout --file <file> --closure 1 <Type>...`,
or MCP `export_layout`) into local types, and the SDK dump's file
(`sdk-dump`, MCP `sdk_dump`: every loaded type) the same way,
replacing types of the same name; a save's `layout` rows go the same way.
Each class or struct becomes a packed struct of its size with every field at
its reflected offset, typed by property; gaps become `pad_<offset>` bytes,
and what has no C type (sets, maps, delegates) becomes a byte blob. Its
return value lists what it skipped or IDA refused; those types are missing,
the rest are in. An SDK dump's globals row of the database's build names
`GObjects`, `GNames`, `GWorld` and `GEngine` at their RVAs
(`globals_named`, `globals_skipped`).

`apply_this(<labels file>)` types the first argument `Class *this` on each
function a label names `Class::Method` (or `Class_Method`, by the longest
prefix that is a local struct type), so the decompiler shows `this->Field`.
Run `import_layouts` first.

## Names both ways

- `name(target, new_name)` names the function holding `target` as yours, so
  `export_names` and `finish` carry it, and types `Class *this` when the name
  fits a local struct. Use it for a function found by hand, such as the
  native function an exec thunk reaches through its vtable.
- `import_labels(path)` (a path, or a list) names a full database of the
  build or a save database from the labels files; the highest-ranked row per
  address. A name you set stays (the label becomes a comment), exec thunks
  become functions. One undo step.
- `export_names(path)` writes every name you gave in that database as `user`
  rows of its build: not IDA's or the compiler's automatic names, not names a
  file brought in, not library names. Names it does not hold stay (a save
  database never wipes what another database named). The next save, import
  or export shows them: a finding named once stays named.

## Labels files

JSON lines `{module, module_size, timestamp, rva, name, kind}`, plus `sig`,
`sig_failed` and `ported_from` once signed or ported. One file holds several
builds (image size and PE timestamp tell them apart); each reader uses only
the running build's rows. Per address the highest rank wins: `user` (a name
a person gave in IDA), `global`, `exec`, `interface`, then the rest.
`export_labels` writes derived `exec` and `vtable` rows and keeps the
others; `export_names` writes `user` rows; the labels tools sign, check and
port them (the skill's signatures reference).
