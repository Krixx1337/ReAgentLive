# IDA loader

The `reagentlive_ida` package (`ida/`) and its loader stub open what
`disasm`'s `save` wrote as a small x64 database, so IDA decompiles those
functions without analysing the whole image. One database per target
build, shared by every agent, grows through each investigation, and names
travel both ways through labels files. Every function and argument is in
the package's docstrings
([`ida/reagentlive_ida/__init__.py`](../ida/reagentlive_ida/__init__.py));
how an agent works with it is the skill's static-tool reference.

## Install and check

Install: [setup, IDA](agents/setup.md#6-optional-ida-integration).
`ida/ida_setup.py --install` puts a path file in IDA's Python
(`--python <exe>` for another) so IDA imports the package from the
checkout or bundle, and copies the stub into IDA's user loaders folder
(`--loaders <dir>` for another), removing older ReAgentLive stubs. IDA's
headless library reads the same folder, so automated sessions work too.
Rerun it after switching IDA's Python.

Without `--install` it only reads, and reports:

- `state`: `current`, `stale` or `missing` (exit code 0, 1 or 2), with
  `why`. `edited: true` on a stub means someone changed it by hand:
  `--install` would overwrite that.
- `client`: how `fetch` runs the Python client, proved by a dry run.
  `direct` (IDA's Python has `msgpack`), `subprocess` (another Python on
  the machine; `REAGENTLIVE_PYTHON` or `python=` pins one) or null
  (`--install` then installs `msgpack` into IDA's Python).
- `store`: whether IDA's Python reaches the shared-workspace code; without
  it the state is `stale`.

After an update nothing needs copying: IDA runs the package from where it
was installed. An open IDA keeps the old code until `rl.reload()` or a
restart.

## Opening a save

A save is JSON lines (`function`, `chunk`, `code`, `data`, `name`,
`layout` rows). Open it in IDA; the loader claims it by its first line,
not its extension. You get the saved bytes at their live addresses, each
function with its chunks, the file's names, its layouts as local types
with `Class *this` on their methods, and one-byte `STUB` segments for
names outside the saved bytes. A UFunction's exec thunk also names the
native function it calls. Writable globals are not saved.

The loader ran when functions are named `fn_<rva>` (or their labels) and
carry a `reagentlive: <module>+<rva>` comment. A database with one segment
at 0 came from IDA's own binary loader: the stub is missing or failed, and
its warning says why.

## One database per build

`ida_workspace` (CLI `tool ida_workspace`) answers which database to open:

```text
<home>/ida/<build key>/workspace.rlsave      the seed save
                       workspace.rlsave.i64  the shared database
                       saves/NNNN-*.jsonl    every save fetch added
                       labels.jsonl          the host's rows of the build
                       manifest.json         build, prefix, labels files, ports
```

`<home>` is `REAGENTLIVE_HOME`, else `~/.reagentlive`; the build key is
`<module>-<timestamp>-<image size>`. The first call for a build ports the
host's labels to it and seeds the database with the functions they name.
`fresh` gives a private database in a temporary folder that changes
nothing shared. Agents opening the same path share one IDA worker, one call
at a time; the files around it take short file locks, and a lock not taken
within 30 seconds falls back to a private copy, with a notice.

## Labels files

JSON lines `{module, module_size, timestamp, rva, name, kind}`, plus `sig`,
`sig_failed` and `ported_from` once signed or ported. One file holds many
builds (image size and PE timestamp tell them apart); readers use only the
running build's rows. Per address the highest rank wins: `user` (a name a
person gave in IDA), `global`, `exec`, `interface`, then the rest.
`export_labels` writes `exec` and `vtable` rows, `rl.export_names` and
`rl.finish` write `user` rows, and the labels tools sign, check and port
them (the skill's signatures reference).
