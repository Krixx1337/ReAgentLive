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

**One server, every game, and mods that keep running.** One setup reaches
every game you inject; drop a mod in a folder and it starts by itself.
Scripts get one generous time limit instead of many strict ones, and big
answers arrive whole.

### New

- **One setup for every game:** your AI reaches every game you inject from
  one MCP server; a new game needs no config change.
- **Drop-in mods:** put a mod's `.lua` file in the game's mods folder and
  it starts every time you inject, no AI needed. `log.txt` there says what
  started, what failed and why ([mods](docs/mods.md)).
- **Mods keep running:** after your AI's session ends, through menus and
  loading screens; one that hits an error restarts by itself
  ([tick mods](.claude/skills/reagentlive/references/tick-mods.md)).
- **Edit whole lists:** add, remove or replace items in the game's arrays
  (inventories, unlocks, loadouts) in one call.
- **Find what uses a value:** ask which Blueprint functions read or write
  a property.
- **Every tool from the command line:** `python -m reagentlive tool <name>`.

### Improved

- **One generous time limit:** a script only stops if it freezes the game
  for 2 seconds. A slow frame is a log line, not a failure, so heavy mods
  and big reads just work.
- **Big answers arrive whole:** no more "changed between ticks" errors on
  large reads and returns.
- **Faster:** cheaper reads, near-instant name lookups, and starting a
  session no longer stutters the game.
- **Easier Blueprint reads:** DoOnce and gate flags, short struct member
  names, and inherited functions by class.
- **Sharper code tools:** more switch tables decoded, big searches paged,
  SDK dumps of just the types you name, and far less memory used.

### Fixed

- **Your pipes are yours:** another account on the PC can no longer
  pretend to be the agent.
- **Signatures next to unreadable code** no longer look unique when they
  aren't.

### Breaking

- **Update and re-inject together:** the Lua library now lives in the DLL,
  so an old DLL with the new tools (or the reverse) is refused. Re-run
  setup to refresh your AI's MCP config. Protocol change: update and
  re-inject.
- **Fewer tools, more Lua:** your AI now does `find`, `get`, `each`, `peek`
  and `read` with a short Lua script (`lua_read`); `script` is `bytecode`,
  `status` is `targets`, `export_layout` is `sdk_dump` with `types`. The
  CLI keeps only `mcp` and `tool`. The status window and `console` are
  gone: read `log.txt` or `mod_list`.
- **Mods outlive the AI session:** stop one with `mod_stop`, or restart it
  with `mod_start` and `replace: true`.
- **Removed Lua helpers** (and what to use): `unreal.route` (`unreal.get`
  or `unreal.describe`), `unreal.alive` (check the object's flags, or call
  `KismetSystemLibrary.IsValid`), `unreal.name_find` and CurveTable reads
  (scripts `lua/ue/name_find.lua`, `lua/ue/curve_table.lua`),
  `native.string` (`mem.cstr`/`mem.wstr`), `rl.deadline_us`
  (`rl.budget_us`).
- **Changed results:** `unreal.rows` returns `rows, next, info`; arrays
  count with `a.count` and index with `a.rows[i]`, not `#a` and `a[1]`.
- **Custom clients and IDA:** clients send no library files any more
  (`Client(library=...)` is gone); delete the old `reagentlive_ida.py`
  from IDA's loaders folder by hand.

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
