# Changelog

What changed in each release. Before 1.0, any minor release can change
how things work; each release says what to do. Releases before 0.6.0 are one
line each.

## Writing entries

- **Write for the user, not the code.** Say what someone can now do, what
  got better or what broke for them, not how it was built.
- **One change, one or two lines.** Lead with the effect in bold; link the
  doc page instead of explaining.
- **Group under New, Improved, Fixed, Breaking.** Merge related changes. A
  feature reworked before release updates its entry; it gets no second one.
- **Leave out** refactors, tests, internal file moves, op numbers, struct
  sizes and fixes to bugs that never shipped.
- **Breaking entries say what to change** ("pass `--all`", "rename X to Y").
- **Protocol changes:** an entry that changes the agent-client protocol
  (a new `protocol_major`) ends with the exact line
  `Protocol change: update and re-inject.`
- **A release opens with a short paragraph** (one to four lines) on what
  it gives the user.

## 0.9.0

**One server, every game, and mods that keep running.** One MCP server
reaches every game you inject; drop a mod into the mods folder and it starts
itself, with a plain log. Scripts get one generous hang guard instead of
many hard limits, big answers arrive whole, and the code tools read more.

### New

- **One MCP server for every game:** it reaches every agent on the
  machine; a new game needs no config. `targets` lists them; other tools
  take `target` (exe name, pid or `prefix:pid`), optional with one agent
  live. A project can scope its names with `names.targets`
  ([extensions](docs/extensions.md)).
- **Mods keep running:** the agent runs up to 4 tick mods itself, after the
  session that started them ends, until `mod_stop`. Loading screens pause
  them instead of striking them out; `mod_list` shows every mod's state,
  strikes, restarts and cost
  ([tick mods](.claude/skills/reagentlive/references/tick-mods.md)).
- **Drop-in mods with a log:** a `.lua` file in
  `.reagentlive\mods\<game exe>\` starts on every load, arming the game
  tick for it. `log.txt` there says, in plain words, what started, failed
  or stopped; `rl.note(text)` adds your own lines ([mods](docs/mods.md)).
- **Mods can wait:** return `'not_ready'` from `on_start()` or `on_tick()`
  to wait and retry instead of striking out, e.g. in a menu.
- **Every MCP tool from the command line:** `python -m reagentlive tool
  <name> key=value` (`tool --list`); read-only unless `--write`.
- **Edit and read whole arrays:** `unreal.set` takes a Lua list;
  `unreal.add`, `remove` and `unique` change one, growing it through the
  game's own copy. `unreal.array_bytes` reads every element at once
  ([writes](.claude/skills/reagentlive/references/engine-calls-and-writes.md#writes)).
- **Find who reads or writes a property:** `unreal.refs{prop =
  'Owner.Prop'}` lists the Blueprint functions using it; `fn` takes a list.
- **Engine calls return strings** ([engine calls](.claude/skills/reagentlive/references/engine-calls-and-writes.md)).
- **Easier Blueprint reads:** `UberGraphFrame.<local>` reads DoOnce and
  gate flags; struct members work by short name (`Skill` for
  `Skill_2_<GUID>`); `Class:Fn` finds inherited functions.

### Improved

- **One generous time limit:** a chunk or mod is killed only after 2 s on
  one tick without a yield (the hang guard); one engine call always
  finishes. `rl.budget_us()` paces loops; a slow `on_tick` is a log line,
  not a strike. Runaway sorts and loops stop within about half a second.
- **Big returns and reads arrive whole:** a value reads on one tick and a
  return encodes in full (past `max_bytes`: `truncated`). No more "changed
  between ticks" errors; a very wide value may hitch a frame instead.
- **Faster everywhere:** proxy reads cost 2 to 5 times less and use far
  less memory, name lookups take microseconds after the first, the core
  DLL's library loads in under 1 ms, and a new session no longer hitches a
  frame.
- **Paused mods say what to do:** `paused` names the tick module's reason
  and next step (e.g. `unreal.draw_arm()`).
- **`sdk_dump` does targeted dumps:** pass `types` (and `closure`) for only
  those types; full dumps keep frames smooth.
- **`bytecode` narrows better:** `match` takes `A|B`, statements list the
  jumps into them, class-default reads get names, and a bad `entry` names
  the nearest ones.
- **Code tools read more switches:** `disasm` lists `jumps_unread` with a
  reason, `save` reads more switch tables, IDA builds the rest, and a
  function's bounds no longer depend on what was analysed before
  ([code tools](.claude/skills/reagentlive/references/code-tools.md)).
- **Lighter code tools:** far less memory, later pages of `xrefs`,
  `touches` and `vcalls` reuse the first, and the helper starts faster.
- **Small additions:** `lua/ue/class.lua` covers widget and anim blueprint
  classes; `shape.is_list(t)`; `mem.modules()` has `timestamp`,
  `native.module` has `size`.

### Fixed

- **No pipe-name squatting:** another local account can no longer slip in
  its own pipe. Release DLLs' pipes are owner-only (you and SYSTEM).
- **Mods share a busy tick fairly,** and a mod stuck at its memory cap
  restarts in a fresh session instead of failing three times in a second.
- **`sig_check` counts a match next to an unreadable hole,** so a signature
  no longer looks unique when it isn't.
- **Safer Draw tick:** it no longer calls the Windows loader, and reads
  the game's headers safely.

### Breaking

- **Re-inject:** the Lua library is now built into the DLL (a library fix
  needs a rebuild and re-inject; `lua/ue/` scripts still apply live), and
  clients find agents by their status section (status protocol major 2,
  [protocol](docs/protocol.md)). Custom clients: stop sending `lua/lib`
  files; `Client(library=...)` and `library_sources` are gone.
  Protocol change: update and re-inject.
- **MCP config:** remove the old `reagentlive` entry and run setup again
  (or drop `--prefix` and `--no-reload`). The `reload` tool is gone:
  reconnect the server after an update. With several agents live, pass
  `target`.
- **CLI is `mcp` and `tool`:** every other command is gone; use `tool
  <name> key=value` (`tool mod_start name=m file=m.lua --write`).
  `--prefix` and `--pid` only filter; pick an agent with `--target`.
  `capture` is `python -m reagentlive.ue.capture`.
- **No status window or `console`:** read `log.txt` in the mods folder or
  `mod_list`. Delete `console.json` from `.reagentlive`. Custom clients:
  no board section; read `mod_list` or the status section.
- **Fewer tools; a chunk does the rest:** the tools are `lua_read`,
  `lua_write`, `describe`, `targets`, `bytecode`, the code tools,
  `export_labels`, `ida_workspace`, `sdk_dump`, `assets_export` and
  `mod_start`/`mod_stop`/`mod_list`. What to change:
  - `find`, `get`, `each`, `peek`, `read`: `lua_read` with
    `unreal.find{...}` (rows first), `unreal.get`, `unreal.each`,
    `unreal.peek`, `mem.read` or `native.decode`.
  - `script` is `bytecode`; `status` is `targets`.
  - `game_thread`: `unreal.draw_find()` (`lua_read`),
    `unreal.draw_arm()` (`lua_write`), `draw.state()`, `draw.off()`.
  - `native_member`: `unreal.native_line(x, offset, 'type Name')` returns
    the line for the native members file. `labels_check` is gone.
  - `export_layout`: `sdk_dump` with `types`, `closure` and `file`.
  - Host verbs and `verbs.py`: run a script with `lua_read file=...`;
    a project's game list moves to `names.targets`.
- **Mods outlive their client:** stop them with `mod_stop`. `mod_start`
  answers once the mod left `starting` and takes `replace: true` instead
  of a stop first. Mods run on game ticks only: before the tick is armed
  they show `paused` (always on the core DLL).
- **One mod path, one names source:** `mod_start` and the mods folder run
  the same built-in library, with display names from
  `mods/<exe>/names.txt` (written from `names.map`; a changed map needs a
  re-inject). Mods get no native members. `targets` `names` shows
  `agent_rows`/`file_rows` instead of `map`
  ([host names](docs/host-names.md)).
- **Arming has no override:** drop `force` from `draw.arm` and
  `unreal.draw_arm`; `draw.state()` no longer reports `prologue`.
- **No `deadline_us`:** remove it from `lua_read`, `lua_write` and chunks
  (`rl.deadline_us()`); pace with `rl.budget_us()`. A kill now reads
  `hang guard: 2000 ms ...`; there is no wall guard.
- **A leaner library:** `unreal.name_find` is `lua/ue/name_find.lua`;
  CurveTables read through `lua/ue/curve_table.lua` (`unreal.rows` reads
  DataTables only). Removed: `unreal.route` (use `unreal.describe`,
  `unreal.get` or `mem.search` plus `unreal.owner`), `unreal.alive` (check
  flags or call `KismetSystemLibrary.IsValid`), `native.string`/`unpack`/
  `layout` (use `mem.cstr`/`mem.wstr`; `native.decode` takes layout text
  only), `shape.fields`/`elements`.
- **Changed returns:**
  - `unreal.rows` returns `rows, next, info`, not a page table.
  - `unreal.refs` row offsets are `"+0x.."` text.
  - `ue.call` and `ue.call_pure` return a third value: string outputs.
  - `lua/ue/snapshot.lua` returns `{ticks, changed, more}`; `same` is gone.
  - `#a` and `a[1]` on a proxy array, set or map raise: use `a.count`,
    `a.rows[i]`, `unreal.array_bytes` or `unreal.entries`.
  - `rl.dict_get`/`dict_keys` on an unloaded dict return nothing and
    `rl.dict_search` returns `{}, false`; check `rl.dict_size`.
- **Python and code helper:** `ue.export.MODULE_KEY_CHUNK` and
  `ue.capture.MAIN_MODULE` are `client.snapshot.IMAGE_KEY`;
  `reagentlive.ue.printer` is `reagentlive.values`; `export.merge_labels`
  is `labels.best`; `ida_store.lock_file` is `fs.lock_file`;
  `targets.process_alive` is `win32.process_alive`; the `*_CHUNK`
  constants and `CodeTools.label_names` are gone. Custom code-helper
  clients: drop `key` from module entries.
- **IDA:** saves carry no `console` row; `fetch`, `workspace` and `finish`
  read from the store manifest only (outside a store pass `files=` or
  `names_file=`); `client_python()` takes no `recorded`. Delete the old
  `reagentlive_ida.py` from IDA's loaders folder by hand.
- **Hosts (C++):** `Agent::AddLibrary` and bytecode chunks are gone; use
  `Limits::hangUs` and `Vm::SliceUs` (`wallUs`, `closeGraceUs`,
  `CallOptions::hangUs`, `Vm::LuaUs` removed). Optional `Module::noTick`
  says why no tick runs.

## 0.8.0

**A full rewrite, and the biggest release yet.** Ask your AI how any game
works, then tell it what to change. Nothing to build: download, set up, and
your AI connects to the running game.

### New

- **Nothing to compile:** ready-made DLLs, no Visual Studio or C++ needed.
  Your AI installs and checks everything ([setup](docs/agents/setup.md)).
- **Your AI explores the game live:** it runs small scripts inside the
  running game, finds values, follows the code that uses them and checks
  its own work while you play.
- **Unreal Engine 4 and 5 by name:** every object, value and function by
  its real name, no dump needed. Read Blueprint logic, call the game's own
  functions, and dump a full SDK in seconds
  ([Unreal](.claude/skills/reagentlive/references/unreal.md)).
- **Mods by describing them:** your AI turns "make reloads faster" into a
  small script that runs every frame; read it, tweak it, share it
  ([tick mods](.claude/skills/reagentlive/references/tick-mods.md)).
- **Works on packed and protected games:** your AI reads the game's code
  and finds its functions even when the executable tries to hide them.
- **Any other Windows game or app:** memory, code and live values on any
  64-bit Windows program.
- **IDA for the deep dives:** one shared database per game build, with
  names going both ways ([IDA](docs/ida-loader.md)).
- **Made for AI assistants:** Claude Code, Codex, Cursor or any assistant
  with MCP. Answers come back sized to fit, and errors say what to try
  next.
- **Your own tools:** add your own commands and scripts to a project
  ([extensions](docs/extensions.md)).

### Breaking

- **0.8 replaces 0.7 completely.** A 0.7 project doesn't upgrade in place:
  set it up fresh with the [setup guide](docs/agents/setup.md) and re-inject
  the new DLL. Your own 0.7 commands move to scripts
  ([extensions](docs/extensions.md)).
  Protocol change: update and re-inject.
- **Files moved:** ReAgentLive now keeps its files in
  `%USERPROFILE%\.reagentlive\` instead of `%LOCALAPPDATA%\reagentlive\`.

## 0.7.0

ReAgentLive lives in your project: a submodule your team clones ready to
use (MCP server, skill, notes and approval mode committed with it), with a
shared dependency cache and CMake presets; and a smaller, more uniform tool
surface: about a third fewer MCP tool-list tokens, one way to page, one
count, one time unit.

### New

- **Wire your agent to any host project:** `tools/agent_link.py --console
  <exe> --dll <dll>` writes the project's MCP server entry, an `AGENTS.md`
  block and pointer skills for the ReAgentLive submodule it carries, for
  a mod of your own or a copy of an example.
  All of it is committed: a clone of the project works with no setup. On a
  machine still missing the MCP SDK or the built console, the skill and
  the `AGENTS.md` block say what is missing and offer setup; the injector
  and IDA are asked about when first needed.
- **Approval is the project's choice, autonomous by default:**
  `reagentlive.json`'s `approval` is `read-only` (reads and pure getters
  only; the agent lists the changes it would make), `auto` (the default:
  values and calls run, saying what each does; code, read-only data,
  vtables, hooks, `calls-start` and `game-thread` `on` are asked) or
  `bypass` (nothing asked). Both but `bypass` ask before the first call on
  a new host or target (setup).
  `agent_link.py` writes the MCP pack ceiling from it: `read-only` keeps
  `modify` out, so no write tool can appear; `auto` and `bypass` allow it.
- **Dependencies download once per machine:** nlohmann/json, Zydis and
  doctest come through a pinned [CPM.cmake](https://github.com/cpm-cmake/CPM.cmake)
  kept in `cmake/`, into a shared source cache (`CPM_SOURCE_CACHE`; unset:
  `%LOCALAPPDATA%\reagentlive\cpm`). A second project's first build needs
  no network.
- **`tools/check.ps1`** checks, and only reads, the machine and a project:
  build tools, Python and its MCP SDK, the submodule, record, built
  console and DLL, MCP entry; each failed item names its fix
  (setup).
  A project wired by hand keeps its own server (name and flags) and its
  own tracked skill folder. No `CLAUDE.md` is made: Claude Code reads
  `AGENTS.md`.
- **Build, check and update a project by script:** `tools/build_project.ps1
  -Check`; `tools/update.ps1` previews what is coming (and whether the
  host headers changed), `-Apply` moves, rebuilds and checks, `-Rollback`
  goes back (update).
- **Later projects ask only about themselves:** the injector, the IDA side
  and your improvement mode are set up once and kept in
  `%LOCALAPPDATA%\reagentlive\machine.json`
  (setup); the agent writes
  nothing else outside the project. The skill reads your improvement mode
  there, so the committed project record holds nothing personal.

### Improved

- **Smaller MCP tool list:** shorter verb help and refusals; `max_chars` and
  the `view` keys are described once in the server instructions; no
  `Example:` lines (`help` and refusals keep them).
- **`xrefs`, `touches` and `sig-bytes` take a pointer chain** as `addr`.
- **`find` pages reuse the first page's `total`** instead of recounting.
- **`tools/ida_setup.py --install` fails loudly** when a Microsoft Store
  Python redirected the loader where IDA does not look, instead of
  reporting it installed.
- **Codex and Cursor get the skill** through the project's
  `.agents/skills` pointer skill (setup);
  **a failed update rolls back** (update).

### Breaking

Setup and docs:

- **Setup puts ReAgentLive into a project; the machine-wide install is
  gone:** your mod, or a new folder started from an example, carries it as
  a submodule; no clone of its own, no user-level MCP entry or skill link,
  and the project record `reagentlive.json` replaces
  `%LOCALAPPDATA%\reagentlive\setup.json` (your improvement mode moves to
  `%LOCALAPPDATA%\reagentlive\machine.json`).
  An install from before: ask your agent to run the
  setup again; it retires the old one first.
- **CMake presets; builds go to `out/build/<preset>`:** the library and
  each example carry the same `CMakePresets.json` (`x64-release` with the
  tests, `x64-debug` without): `cmake --preset x64-release`, `cmake --build
  --preset x64-release`, `ctest --preset x64-release`. A project made from
  an example copies it too; it builds into `out/build/x64-release` (was
  `build/`), logs in `out/logs`, `console_api.py` in `out/`. Such a
  project: copy `CMakePresets.json` from its example, set `out/` and
  `CMakeUserPresets.json` in `.gitignore`, and run `tools/agent_link.py`
  with the new `--console` and `--dll` paths.
- **Lessons live in the project:** `.reagentlive/lessons/` in the project
  root, committed with it by default so they survive a reinstall and reach
  the team (was `%LOCALAPPDATA%\reagentlive\lessons\`, lost with the
  machine). Setup moves old ones in; to keep them private,
  list the folder in your `.gitignore`.
- **The docs index is `docs/README.md`** (was `docs/INDEX.md`): fix the
  `ReAgentLive docs:` line in your agent's instructions file. Commands
  are in `docs/commands/README.md`, design in `docs/design/`.

Verbs and args:

- **Renamed args:** `route` `outer` → `up`; `name-refs` `index` →
  `name_index`; `describe` `index` → `slot`; `disp-scan` `disps` →
  `offsets`; `assets-export` `cls` → `classes`; `each`/`call-each`
  `seconds` → `duration`; `disasm` `function` → `whole`, `follow` → `jumps`;
  `xrefs` `all` → `loose`.
- **`calls-start` takes `object` only** (instance or class); an instance
  records only its own calls. `release` `object` is a string like `call`'s.
- **`watch-stop` and `calls-stop` are gone:** pass `stop` to `watch-read`
  or `calls-read`.
- **`touches` `reads` → `access`** (`write`, `read`, `any`; default `any`),
  as `disp-scan`; `read` now counts read-modify-writes, not `lea`.
- **Time args are seconds as a number:** `duration` and `search` `wait` take
  fractions; `wait` must be above 0.
- **`usage` takes `scope`** (omitted: this session; `"sessions"`; `"all"`;
  a session id) instead of `report` and `session`; advice is
  `only: ["advice"]`.
- **`timed-writes` is in the `modify` pack** (was `observe`).
- **MCP output schemas are opt-in:** `--output-schemas on` (`compact` is
  gone; `off` is the default).

Results:

- **One cursor:** continue with a result's `next_cursor` as `view.cursor`
  (was `view.start`, `search` `scope.start`, `disasm` `next` + `resume`);
  `search` `scope.start` → `scope.from`. `capped` means a cut with no way
  to the rest, so `disp-scan` drops it.
- **One count, `total`** (after filters, before the row cut, every page):
  replaces `matched`, `omitted` and `filtered`; `get` and `script` drop it.
- **`from` is where a page began;** address keys are `scan_from`/`scan_to`
  (`search`, `search-job`, `disp-scan`, `touches`); `disasm` `followed`
  rows say `source`/`target`; `labels-port` `from` → `from_build`; `call`
  arrays' `start` → `from`.
- **`ref` is an id, `object` the `{ref, name, class}` struct:** `calls-read`
  rows' `object` → `ref`; address-valued `object` → `object_addr`
  (`calls-start`, timed writes).
- **Times are milliseconds in `_ms` keys:** `seconds` → `duration_ms`
  (`each`, `call-each`, `calls-start`); watch `ms` → `duration_ms`, rows'
  `us` → `at_ms`, gaps → `start_ms`/`end_ms`; change and `calls-read` rows'
  `ms` → `at_ms`; `census` `ms` → `scan_ms`; `run` and `usage` `ms` →
  `elapsed_ms`; `run_status` `seconds` → `elapsed_ms`. An older `usage`
  baseline is refused: save it again.

## 0.6.0

Ask a live game where its objects live, and keep exploring while long
calls run: `owner` and `route` answer "who holds this and how does the
engine reach it" in a call each, clients share the agent in short turns,
plans run in the background, and IDA names native functions in one step.

### New

- **`owner` and `route`:** which object, field path or container element
  holds an address, and the shortest field paths from a root to an object.
  Protocol change: rebuild and re-inject.
- **IDA names a UFunction's native function** and types its `this`;
  `workspace()` and `finish()` do IDA start and finish in one call each
  ([IDA loader](https://github.com/Krixx1337/ReAgentLive/blob/v0.6.0/docs/commands/ida-loader.md#opening-a-save)).
- **Background runs:** a plan runs in its own console while you keep
  exploring: `run_status`, `run_read`, `run_stop`.
- **`vtable` `slots` and `parts`:** pick slots, or list an object's
  interface tables.

### Improved

- **"Update ReAgentLive" is enough:** the skill follows the newest update
  procedure from `origin/main`; submodule hosts get their own checked steps
  (update).
- **Clients share the agent in short turns:** any number of consoles,
  sessions and MCP calls attach at once.
- **Long verbs print progress** on stderr.
- **The skill learns on its own in `user` mode.**
- **Concurrent consoles keep their files whole**, and MCP agents load the
  skill first.

### Fixed

- **`save.callees` no longer skips a callee behind a one-byte decoy entry.**

### Breaking

- **The IDA side is set up once, not copied:** run
  `python -I tools/ida_setup.py --install`
  ([IDA loader](https://github.com/Krixx1337/ReAgentLive/blob/v0.6.0/docs/commands/ida-loader.md#install)). IDA `import_labels`
  returns a dict; read the keys.
- **Local lessons moved** to `%LOCALAPPDATA%\reagentlive\lessons\`; move
  the lines of an old `references/local-lessons.md` into `lessons\general.md`.
- **`Session(hold=...)` is gone:** drop the argument. A busy agent now
  refuses the call as `busy` instead of the console; C++ `Client::Attach`
  no longer returns `Busy`.
- **`vtable` lost `count` and `table`:** pass `view.limit` for the first N
  slots.

## 0.5.0

Plain JSON calls with refusals that show the fix, sessions that load only
the tools they need, Blueprint logic that reads like code, and readable
pseudocode in IDA in one step. Several verbs were renamed or merged; the
old forms are refused with the new name.

## 0.4.0

Any UE5 game without an SDK dump, engine calls from any host, and output
that costs an agent far less.

## 0.3.0

Cheaper agent sessions, engine calls that survive a fault, and an Unreal
pack that keeps working after a game patch.

## 0.2.0

AI agents get MCP tools: one tool per console verb, with checked
arguments and typed results. Modes became verbs (`sig-check`,
`watch-start`, `pin-list`, ...); hosts give verb rows instead of
`hostHelp`.

## 0.1.0

First versioned release: in-process agent, Unreal pack, native work,
console and Python client, IDA label importer, generic host and the
`reagentlive` skill.
