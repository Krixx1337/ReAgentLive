# Changelog

ReAgentLive follows semantic versioning. Before 1.0 the API and the wire
layout can change in any minor release; agent and client are always built
from the same revision, and the handshake's layout check refuses a
mismatched pair. The version lives in `pyproject.toml`. Releases
before 0.6.0 are one line each; git history has the detail.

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

## 0.8.0

ReAgentLive 0.8.0 replaces the 0.7 agent entirely: a prebuilt DLL runs your
AI's Lua inside the target, and a Python client serves it as MCP tools and a
CLI, with code tools on module snapshots, Unreal by name with no dump, and
IDA integration. 0.7 projects don't upgrade in place: set up fresh with the
[setup guide](docs/agents/setup.md).

### New

- **Lua 5.5 inside the target:** `lua_read` / `lua_write` run chunks on the
  target's tick in named or one-off sessions, with memory caps, a deadline
  per call, fault-safe reads and `rl.yield()` to go on next tick
  ([chunks](.claude/skills/reagentlive/references/chunks.md)).
- **Prebuilt, no C++ toolchain:** a core DLL for any Windows x64 process and
  an Unreal one, loaded with any DLL loader; your AI installs, checks and
  updates them ([setup](docs/agents/setup.md),
  [update](docs/agents/update.md)).
- **Results made for an AI:** one JSON document per call, a digest past
  `max_chars` naming what was cut, and errors that give the closest names
  and the next step
  ([results](.claude/skills/reagentlive/references/results-and-sessions.md),
  [errors](.claude/skills/reagentlive/references/errors.md)).
- **Memory and native objects:** `mem.search` for bytes or text, `peek` for
  what an address holds, `native.*` for vtables, MSVC class names, pointer
  chains and typed layouts, `diff.*` across an action
  ([native objects](.claude/skills/reagentlive/references/native-objects.md)).
- **Unreal 4 and 5 by name, no dump:** `find`, `get`, `each`, `read` and the
  `unreal.*` library read objects, fields, path names, DataTables,
  CurveTables and delegates; typed proxies read `p.Field` and call
  `p:Fn{...}` like an SDK
  ([unreal](.claude/skills/reagentlive/references/unreal.md)).
- **Call the game's functions and write fields:** `unreal.call`,
  `unreal.call_pure` and `unreal.set`, every input checked before the
  engine runs
  ([engine calls and writes](.claude/skills/reagentlive/references/engine-calls-and-writes.md)).
- **Unreal scans and Blueprints:** `field_find`, `name_find`, `census`,
  `owner`, `overrides`, `interfaces` and world helpers span ticks and
  loading screens; `script` decodes a function's bytecode, and
  `unreal.refs` lists the Blueprints that call it
  ([scans](.claude/skills/reagentlive/references/unreal.md#scans)).
- **SDK dumps and asset exports:** `sdk_dump` writes every class, struct,
  enum and function to one file per game build; `assets_export` writes live
  objects as JSON files to grep and diff between builds.
- **Tick mods:** `mod_start` runs Lua's `on_tick()` every game tick;
  `python -m reagentlive mod run <file.lua>` runs mods without an AI
  ([tick mods](.claude/skills/reagentlive/references/tick-mods.md)).
- **Code tools on module snapshots:** `disasm`, `xrefs`, `touches`,
  `disp_scan`, `vcalls`, `sig_check` and `sig_bytes`, with function bounds
  where the exception table has none; snapshots are copied once per build,
  and labels (`labels_sign`, `labels_port`) follow a patch by themselves
  ([code tools](.claude/skills/reagentlive/references/code-tools.md),
  [signatures](.claude/skills/reagentlive/references/signatures.md)).
- **Host names:** a workspace's display names, native members and labels
  show in results and code tools
  ([host names](docs/host-names.md)).
- **IDA integration:** `export_labels` and `export_layout` for IDA, and
  `ida_workspace` opens one database per build that parallel agents share,
  seeded with every labelled function
  ([IDA loader](docs/ida-loader.md)).
- **Your own tools and clients:** a workspace's `verbs.py` and Lua scripts
  become MCP tools and CLI commands, and Python edits reach the MCP server
  without a client restart ([extensions](docs/extensions.md)); the
  wire protocol is documented ([protocol](docs/protocol.md)).

### Breaking

- **Everything from 0.7 is replaced:** there is no C++ library to link into
  your own host, no console, no tiers, and none of 0.7's commands, MCP tools
  or project scripts (`agent_link.py`, `check.ps1`). Install 0.8 with the
  [setup guide](docs/agents/setup.md), and port your own commands to
  `verbs.py` and Lua ([extensions](docs/extensions.md)).
  Protocol change: update and re-inject.
- **The machine folder is `%USERPROFILE%\.reagentlive\`**
  (`REAGENTLIVE_HOME` overrides it), not `%LOCALAPPDATA%\reagentlive\`.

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
