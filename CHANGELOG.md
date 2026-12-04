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

## Unreleased

### New

- **One MCP server for every game:** the `reagentlive` server reaches every
  agent on the machine, whatever DLL or prefix; a new game needs no config
  change. `targets` lists them; every other tool takes `target` (exe name,
  pid or `prefix:pid`), which may be left out with one agent live; each
  answer names its target. A project's `reagentlive.json` may list its
  games under `names.targets`, so its names apply there only
  ([extensions](docs/extensions.md)).
- **Mods keep running:** the agent runs tick mods itself, so a mod goes on
  after the AI session, MCP server or terminal that started it ends, until
  any client stops it (`mod_stop`, a read-only server too). Up to 4 at
  once; a loading screen or a stalled frame pauses them (their 10 s
  start and stop caps too) instead of striking them out
  ([tick mods](.claude/skills/reagentlive/references/tick-mods.md)).
- **A log of your mods:** each inject of a prebuilt DLL writes `log.txt`
  in the game's mods folder, in plain words: the mods found, the game
  tick, each mod's start, errors (with the line), restarts and stops. The
  last one is kept as `log.prev.txt`; `rl.note(text)` adds your own lines
  ([mods](docs/mods.md#the-log)).
- **Mods that start on their own:** drop a mod's `.lua` file into
  `.reagentlive\mods\<game exe>\` in your user folder and the Unreal DLL
  starts it on every load, arming its game tick for it; a broken file
  shows `off` with why, and a crash during the start skips the mods once
  ([mods](docs/mods.md)).
- **Mods can wait:** return `'not_ready'` from `on_start()` or `on_tick()`
  and the mod waits and retries instead of striking out, so it can start
  in a menu ([tick mods](.claude/skills/reagentlive/references/tick-mods.md)).
- **Every MCP tool from the command line:** `python -m reagentlive tool
  <name> key=value` (`tool --list` shows them); read-only unless
  `--write`. A new tool needs no CLI change.
- **Edit arrays:** `unreal.set` takes a whole array as a Lua list, and
  `unreal.add`, `unreal.remove` and `unreal.unique` change one, for
  elements that own no memory (structs the engine marks plain), and for
  structs whose arrays and strings are given empty (for `add`, `remove`
  and `unique`, the existing elements' too). `set` and `add` grow
  an object's own array past its capacity through the game's own copy, no
  game function needed ([writes](.claude/skills/reagentlive/references/engine-calls-and-writes.md#writes)).
- **Read a whole array at once:** `unreal.array_bytes(x, path)` gives
  every element's raw bytes in one read (316 elements in a quarter of a
  millisecond, 8 MiB at most), with the count and element size.
- **Find who reads or writes a property:** `unreal.refs{prop =
  'Owner.Prop'}` lists the Blueprint functions using it, with how many
  of the uses assign it (`writes`).
- **Engine calls return strings:** a function with a string output now
  runs; the text comes back and the engine frees its memory. Other
  outputs that own memory are still refused, with the reason
  ([engine calls](.claude/skills/reagentlive/references/engine-calls-and-writes.md)).
- **Uber graph locals:** `unreal.get(obj, 'UberGraphFrame.<local>')` reads
  a Blueprint's DoOnce and gate flags.

### Improved

- **`mod_list` shows every mod** in the agent, whoever started it: id,
  state (`waiting` during a restart), why it waits, strikes, restarts,
  ticks, `overruns`, cost (`on_tick` only; `on_start`'s time is
  `start_us`) and uptime.
- **Cheaper mods:** proxy field reads cost 2 to 5 times less, and
  `unreal.alive` about 90 times less, so a tick mod can do far more per tick.
  A proxy of a new class keeps about 1 KB instead of 50 KB, so a mod can
  touch hundreds of classes in one session.
- **`unreal.refs{fn = {...}}`** takes a list of functions in one walk; rows
  say which entries they call (`matched`).
- **Faster name lookups:** after the first, finding an object by exact name
  takes microseconds instead of many ticks, so a mod with many names
  starts in about 1 s instead of 5.
- **`bytecode` narrows better:** `match` takes alternatives (`A|B`) and
  lists only the events that match; each statement lists the jumps
  entering it (`from`); `entry` and `to` take `"0x.."` text as printed.

- **Smaller, faster core library:** a DLL without the Unreal module loads
  only the game-free library (a quick call: about 0.8 ms instead of 5 ms).
- **Big returns arrive whole:** a returned value is encoded on its call's
  last tick; past `max_bytes` it keeps what fits and says `truncated`.
- **Paused mods say what to do:** with no game tick, `paused` (and a
  game-thread `unavailable` error) gives the tick module's reason and next
  step, e.g. `the Draw tick is not armed: unreal.draw_find() …, then
  unreal.draw_arm() …`.
- **`sdk_dump` does targeted dumps:** pass `types` (and `closure`) to dump
  only those types and what they need, with no table walk.
- **`lua/ue/class.lua` lists functions for every class kind,** widget and
  anim blueprint classes included. New: `shape.is_list(t)`.
- **Reads land whole on one tick:** `unreal.get`, `entries`, `decode`, call
  outputs and each `rows` row read a value in one frame, never stitched from
  two; a very wide value can hitch a frame instead. The "value changed
  between ticks" errors are gone (`rows` still reports a changed table).
- **Code tools use far less memory:** `xrefs` and other tools with live
  bytes no longer copy the whole module (about the image's size less peak
  memory), and later pages of `xrefs`, `touches` and `vcalls` reuse the
  first page's answer instead of scanning again.
- **The code helper starts faster:** its Rizin libraries are copied once
  per version; a start hashes only the helper itself.
- **`disasm` says where branches may be missing:** `whole` and `save` list
  `jumps_unread`, the indirect jumps no switch table it reads answers, each
  with a `reason` (`table_in_hole` may clear once holes fill)
  ([code tools](.claude/skills/reagentlive/references/code-tools.md)).
- **`save` reads more switch tables:** ones whose base register was loaded
  long before the switch, and ones bounded by a mask instead of a compare.
- **IDA builds the switches `disasm` can't size:** `save` carries their
  table bytes (`jumps_unread` `window`), and the IDA loader decodes the
  dispatch again after analysis, so Clang-style switches with no bound
  open as switches.
- `mem.modules()` rows carry the image `timestamp`; `native.module` results
  carry `size`.

### Fixed

- **Functions no longer come out cut short** after another was analysed:
  `disasm` `whole` and `save` bound a function with a switch the same
  whatever the helper analysed before.
- **`bytecode` entry:** an `entry` that is not a statement start now fails
  naming the nearest ones, instead of "unknown opcode" noise.
- **Blueprint struct members by short name:** `Skill` finds
  `Skill_2_<GUID>` in `unreal.field`, `unreal.get` paths, proxies and
  struct keys of `unreal.set` and calls; a name miss lists close names, not
  every field; two members with one short name are reported as ambiguous.
- **One time limit, and it's generous:** a chunk or mod is killed only after
  2 s on one tick without a yield, engine calls included (the hang guard);
  one engine call always finishes. The tick budget only paces loops
  (`if rl.budget_us() < 1000 then rl.yield() end`). A mod's slow
  `on_tick` is a `slow:` line in the log, never a strike. A heavy read or
  return may hitch a frame instead of failing.
- **A session stuck over its memory cap closes:** a call with `close`
  always runs, and the session collects its garbage after a cap kill. A
  mod failing at the cap restarts in a fresh session instead of failing
  three times in a second; at the soft cap its `on_stop()` runs first.
- **Every mod runs when the tick is busy:** calls take turns starting
  first once the tick budget is spent, instead of the newest mods
  waiting.
- **`unreal.set` errors** name `unreal.set`, not `unreal.call`.
- **No more frame hitch on a new session:** its first call compiled the
  whole shipped library in one frame (about 5 ms) before running; it now
  compiles over a couple of frames within the tick budget,
  so other calls and mods still run meanwhile.
- **Arrays of structs holding id wrappers can be written:** `unreal.set`,
  `add`, `remove`, `unique` and `ue.array_set` take elements whose
  struct members the engine never destroys (no destructor) though it does
  not mark them zero-constructed, such as an id wrapper around an
  unreflected integer; they go through the engine's own copy, and a kept
  element keeps its unreflected bytes.
- **Array refusals name the real reason:** the member that fails and why
  (no reflected member at an offset, a static array, a destroyed struct),
  instead of a generic rule list; a Blueprint member shows by its short
  name (`Attachment`, not `Attachment_4_<GUID>`) when no other member
  shares it, in packing errors too. The `add`/`remove`/`unique` refusal
  warns that `unreal.set` of the whole array drops every element's
  arrays and strings, instead of suggesting it.
- **`bytecode` names class-default reads** (`X.default.Prop`) instead of
  an address.
- **`Class:Fn` names inherited functions** in `unreal.ref` and `unreal.find`.

- **`sdk_dump` keeps frames smooth:** it reads 1000-row pages, so each
  page's return stays well under a frame's budget.
- **No pipe-name squatting:** both pipe hosts create the next instance as
  the first one whenever none of theirs is open, so another local account
  can't slip in its own pipe in between.
- **`sig_check` counts a match next to an unreadable hole,** so a signature
  no longer looks unique when it isn't.
- **Paged `xrefs`, `touches` and `vcalls` answers** are re-queried once
  their snapshots or the build change.
- **A runaway can't freeze the game for long:** `table.sort`, loops of
  costly calls and a returned value's encoding all stop at the hang guard
  (within about half a second past it).
- **The release DLLs' pipe is owner-only** (this user and SYSTEM); a failed
  listen is retried, and a short write drops the client.
- **The Draw tick no longer calls the Windows loader** to find a vtable's
  module, and reads the game image's headers safely.

### Breaking

- **Arming the game tick has no override:** `draw.arm{force = true}` and
  `unreal.draw_arm{force = true}` are gone, and `draw.state()` no longer
  reports `prologue`. Arming checks one thing: the viewport's Draw entry
  lies in the game's own code; it refuses anything else. Drop `force`.
- **The MCP server no longer reloads its Python:** the `reload` tool and
  `--no-reload` are gone; drop `--no-reload` from your MCP config. After an
  update, reconnect the MCP server. `python -m reagentlive tool <name>`
  always runs the code on disk.
- **No status window and no `console` command:** the Unreal DLL no longer
  opens a window on inject, and `python -m reagentlive console` is gone:
  read `log.txt` in the game's mods folder instead
  ([mods](docs/mods.md#the-log)), or `mod_list`. Delete `console.json`
  from your `.reagentlive` folder; setup no longer writes it, and Rich is
  no longer installed. The agent publishes no board section any more:
  custom clients read `mod_list` or the status section.
- **Fewer tools; a chunk does the rest.** The MCP tools are now
  `lua_read`, `lua_write`, `describe`, `targets`, `bytecode`, the code
  tools, `export_labels`, `export_layout`, `ida_workspace`, `sdk_dump`,
  `assets_export`, `mod_start`, `mod_stop` and `mod_list`. What to change:
  - `find`, `get`, `each`, `peek`: `lua_read` with `unreal.find{...}`
    (rows first, then more and note), `unreal.get(x, path)`,
    `unreal.each{...}`, `unreal.peek(a)`; `read`: `mem.read(a, n)` or
    `native.decode(a, layout)`.
  - `script` is `bytecode` (same arguments).
  - `status`: `targets` (each agent's generation, `forced`, tick ages, `modules`,
    `names`).
  - `game_thread`: `unreal.draw_find()` in `lua_read`, `unreal.draw_arm()`
    in `lua_write` (a read-only server cannot arm), `draw.state()`,
    `draw.off()`.
  - `native_member`: `unreal.native_line(x, offset, 'type Name')` checks
    the member and returns the `line` to append to the host's native
    members file.
  - `labels_check`: gone; code tools still name checked labels.
  - Host verbs and `verbs.py` are gone: run a project script with
    `lua_read file=...` (`describe` lists them); a project's game list moves
    to `names.targets` in `reagentlive.json`.
- **The CLI is `mcp` and `tool`:** `run`, `describe`, `status`,
  the code-verb commands, `ida-workspace`, `verb`, `mod start/stop/list`,
  `game-thread`, `export-labels`, `export-layout`, `sdk-dump` and
  `assets-export` are gone: use `tool <name> key=value` (`tool lua_read
  file=x.lua`, `tool mod_start name=m file=m.lua --write`). `capture` is
  `python -m reagentlive.ue.capture`.
- **`#a` and `a[1]` on a proxy array, set or map copy raise** (they read 0
  and nil before): use `a.count` and `a.rows[i]` (the first 16); read every
  element with `unreal.array_bytes` or page with `unreal.entries`.
- **The MCP entry takes no `--prefix`:** remove the old `reagentlive` entry
  and run setup again (or delete `--prefix <name>` from its args). With
  several agents live, a call without `target` fails and lists them.
- **CLI:** `--prefix` and `--pid` only filter; pick an agent with
  `--target`.
- **Re-inject the agent** built from this release: clients find it by
  its status section, and it writes `log.txt`.
- **`mod_start` answers once the mod left `starting`** and takes
  `replace: true` instead of a stop first.
- **Mods no longer end with their client:** stop them with `mod_stop`
  when done; a server exit leaves them running.
- **Mods run on game ticks only, from the start:** before the game tick
  is armed a new mod shows `paused` with why (`paused`: `arming: ...` or
  `tick not armed: ...`) instead of running off the game thread; arm it
  (`unreal.draw_arm()`) and it starts. On the core DLL, which has no game tick, mods stay paused.
- **No `deadline_us`:** remove it from `lua_read` and `lua_write`, and
  `rl.deadline_us()` from chunks; pace loops
  with `rl.budget_us()`. A `deadline (N us)` kill is now
  `hang guard: 2000 ms on one tick without a yield, engine calls included`;
  there is no wall guard any more.
- **`rl.dict_get` and `rl.dict_keys` on a dict that is not loaded return
  nothing, and `rl.dict_search` returns `{}, false`,** instead of raising:
  check `rl.dict_size` to tell a missing dict from a missing key.
- **`unreal.alive`** rechecks a held object with the engine every 250 ms,
  not on every call; a pending-kill answer stays false.

- **`unreal.rows`** returns the rows first, then `next` and `info`, as
  the scans do: write `local rows, next, info = unreal.rows(t, {...})`
  instead of reading `page.rows` and `page.next`.
- **`unreal.refs` row offsets** are `"+0x.."` text, as `bytecode` prints
  them: `tonumber(row.offset:sub(2))` for a number.
- **`ue.call` and `ue.call_pure`** return a third value, the string
  outputs' texts by parameter offset.
- **Agents are found by their status sections;** the
  status section carries the uptime. A `targets` row's `mods` comes with
  `modules` from the short call (a busy agent has none). Custom clients:
  status protocol major 2 ([protocol](docs/protocol.md)).
  Protocol change: update and re-inject.
- **One mod path, one names source:** a mod runs the same from
  `mod_start` and from the mods folder: the agent's built-in library, and
  display names from `mods/<exe>/names.txt`, which the MCP server writes
  from the project's `names.map` ([host names](docs/host-names.md)). A
  changed map needs a re-inject; mods get no native members. `targets`
  `names` shows `agent_rows` (the rows the agent holds) and `file_rows`
  (the names file's now; a different count: re-inject) instead of `map`.
  Names off (`enabled: false`, or a game outside `names.targets`) hides
  the names file's names from chunks and from mods a client starts.

- **Code helper requests:** unknown keys in a module entry are refused; the
  client no longer sends `key`. A custom client must drop it.
  `CodeTools.label_names` is removed.
- **Python:** `ue.export.MODULE_KEY_CHUNK` and `ue.capture.MAIN_MODULE` are
  gone; use `client.snapshot.IMAGE_KEY` (nil means the main module).
- **IDA:** saves carry no `console` row (an old save with one is refused);
  `fetch`, `workspace` and `finish` read the prefix, pid and labels from the
  store manifest only (outside a store, pass `files=` or `names_file=`);
  `client_python()` takes no `recorded` argument. `--install` no longer
  removes the old one-file loader: delete `reagentlive_ida.py` from IDA's
  loaders folder by hand.
- **The Lua library is built into the DLL:** every session runs the agent's
  own copy (the core's part, plus the Unreal module's in Unreal DLLs); the
  client sends only a call's own files. A library fix needs a DLL rebuild
  and a re-inject; scripts in `lua/ue/` still apply on the next call.
  Custom clients: stop sending `lua/lib` files. `Client(library=...)` and
  `library_sources` are gone. Protocol change: update and re-inject.
- **A leaner library; rare helpers are scripts:** `unreal.name_find` is
  `lua/ue/name_find.lua` (args `{text, max, exact, cursor}`); CurveTables
  read through `lua/ue/curve_table.lua` (args `{table, first, n, match}`),
  and `unreal.rows` reads DataTables only. Removed: `unreal.route` (use
  `unreal.describe`, `unreal.get`, or `mem.search` plus `unreal.owner`),
  `unreal.alive` (check flags, or call `KismetSystemLibrary.IsValid`
  through `unreal.statics`), `native.string`/`unpack`/`layout` (use
  `mem.cstr`/`mem.wstr`; `native.decode(a, 'layout text')` takes text
  only), `shape.fields`/`elements`.
- **Hosts:** `Agent::AddLibrary` and bytecode chunks are gone.
  `Limits::wallUs`, `Limits::closeGraceUs`, `CallOptions::hangUs` and
  `Vm::LuaUs` are removed (use `Limits::hangUs`, `Vm::SliceUs`);
  `Module::noTick` (optional) lets a tick module say why no tick runs.
- **`export_layout` is gone:** use `sdk_dump` with `types`, `closure` and
  `file`; its result has `types`/`fields`/`enums`/`missing`/`capped`.
- **Python moves:** `reagentlive.ue.printer` is `reagentlive.values`
  (`code.verbs._number` is `values.number`); `export.merge_labels` is
  `labels.best`; `ida_store.lock_file` is `fs.lock_file`;
  `targets.process_alive` is `win32.process_alive`. The export and asset
  `*_CHUNK` constants are gone; their Lua is in `lua/ue/*.lua`.
- **`lua/ue/snapshot.lua`** returns `{ticks, changed, more}` with raw
  `before`/`after` values and `[i]` list paths; `same` is gone.
- **Single values no longer fail with "changed between ticks":** a value
  reads whole on one tick; `rows` still reports a table that changed
  between rows.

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
