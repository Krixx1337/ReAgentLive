# Mods: drop a file, play

Put a mod's `.lua` file in your game's mods folder and it starts every
time you inject ReAgentLive into that game. No AI, no terminal, no
setup per mod.

## Get started

1. **Set up ReAgentLive once** (your AI does it with the setup guide).
2. **Inject the Unreal DLL into the game once.** That creates the
   game's mods folder:
   `%USERPROFILE%\.reagentlive\mods\<game exe name>\`, the exe name
   without `.exe` (with `REAGENTLIVE_HOME` set: `<that>\mods\<game exe
   name>\`). The status window shows the exact path at the bottom.
3. **Drop `.lua` files in that folder.** Each file directly in it is one
   mod, named after the file. They start in alphabetical order.
4. **Inject again.** Your mods start as soon as the game runs.

- **Turn a mod off:** rename it (`fly.lua.off`) or move it into a
  subfolder, then inject again.
- **Up to 4 mods** run at once.
- **Save files as UTF-8** (any editor's default). UTF-16 is refused.
- **The core DLL** has no game connection: its mods stay paused. Use the
  Unreal DLL for mods.

## The log

Every inject writes what happened to `log.txt` in the mods folder, in
plain words, one line each, with the time:

```text
16:01:09.120  reagentlive-unreal 0.8.0 in process 4242
16:01:09.121  mods folder: C:\Users\you\.reagentlive\mods\MyGame-Win64-Shipping
16:01:09.125  mods started: broken_mod, fly; arming the game tick
16:01:09.125  game tick: arming: waiting for the game viewport
16:01:10.402  game tick: armed
16:01:10.410  names: none (no C:\Users\you\.reagentlive\mods\MyGame-Win64-Shipping\names.txt)
16:01:10.431  mod broken_mod: off: broken_mod.lua:3: ')' expected near 'end'
16:01:11.517  mod fly: running
16:01:12.002  mod fly: found the player
```

- **Open it** in any editor while the game runs. To watch it live:
  `Get-Content -Wait "$env:USERPROFILE\.reagentlive\mods\<game exe name>\log.txt"`.
- **A fresh log every inject;** the one before is kept as `log.prev.txt`.
- **Your own lines:** `rl.note('found the player')` in a mod writes
  `mod <name>: found the player`.
- **Two copies of the game at once:** the second writes
  `log-<process id>.txt`.
- **At most 1 MB** per log; past it, one `log full` line and nothing more
  until the next inject.

## The status window

Injecting the Unreal DLL opens a window that shows, at a glance, whether
your mods work:

```text
 ReAgentLive - MyGame-Win64-Shipping                      ● Running

 MODS
  ✗ broken_mod    stopped: line 3 has a typo (')' expected). Fix the file, then re-inject.
  ‖ fly           waiting: the game is loading
  ✓ maps          running · 14s

 Game impact: about 1% of a frame

 ACTIVITY
  16:01:09  Found the mods folder
  16:01:09  Starting broken_mod, fly, maps...
  16:01:10  ✓ Connected to the game
  16:01:11  ✓ maps is running
  16:01:11  ✗ broken_mod stopped: line 3 has a typo (')' expected)

 Mods folder: C:\Users\you\.reagentlive\mods\MyGame-Win64-Shipping
 Drop .lua files there and re-inject. You can close this window any time.
```

- **The top line** says how it's going: **Running** (green), **Starting...**,
  **Not connected to the game** (red, with why), **Reconnecting...** (you
  injected again) or **Game closed**.
- **Mods** lists broken ones first (red), then waiting ones (yellow), then
  running ones (green). A mod waits while the game loads, or while it says
  it isn't ready (a menu, no player yet).
- **Game impact** is how much of a 60 fps frame your mods take together.
  Above 10% it warns that some mods are heavy.
- **Activity** is what just happened, newest last.
- **Closing:** it closes on its own 5 s after the game exits. If the game
  crashed or a mod broke, it stays open with what went wrong until you
  press Enter. Injecting again into the same game reuses the open window.
  Closing it yourself changes nothing in the game.
- **Old consoles** show `[ok] [x] [..]` instead of the symbols.

### When something goes wrong

| The window says | What to do |
|---|---|
| line 3 has a typo | Fix that line of the file, then re-inject. |
| stopped after 3 errors: line 12: ... | The mod keeps failing while running. Check it or ask your AI to fix it. |
| the file is saved as UTF-16 | Re-save it as UTF-8, then re-inject. |
| the file is too big | A mod file can be at most 1024 KB. |
| skipped: only 4 mods can run at once | Remove a mod from the folder, then re-inject. |
| skipped: another mod has the same name | Two files give the same mod name: rename one. |
| Last time the game crashed while mods were starting | The mods were skipped once. Fix or remove the mod that crashed, then re-inject. |
| Not connected to the game | Re-inject. If it keeps happening, the game may not be supported yet. |
| waiting: the game is loading | Nothing: the mod goes on when the game runs again. |
| had a problem, restarting (1 of 3) | Nothing yet: the mod restarts on its own; after 3 errors it stops. |
| slow at times (it can make the game stutter) | The mod does a lot in one frame. It keeps running; ask your AI to spread its work over frames. |
| the mod froze the game | The mod ran half a second in one frame and was restarted. Check it or ask your AI to fix it. |
| anything else | Ask your AI to look at it. |

### Turn the window off or on

Set `"console"` to `false` or `true` in
`%USERPROFILE%\.reagentlive\console.json`
(`<REAGENTLIVE_HOME>\console.json` when that is set). Setup writes this
file; leave `"command"` alone (it is the Python that runs the window,
starting with its full path; an update rewrites it).

**No window?** Run `python -m reagentlive console --details` by hand while
the game runs: its events say why. Usually: no `console.json` (run setup),
an invalid file, a command without a full path or that failed to start, or
a game whose launcher does not let child windows outlive it.

### For developers

`python -m reagentlive console` opens the same window by hand (it follows
every game with an agent). `--details` shows the raw view instead: pids,
tick rate, costs in µs, Lua memory, strikes and the agent's own event
texts; `--verbose` adds owners and calls; `--json` streams every field for
other tools. Mods from the folder are ordinary tick mods: `mod_list` shows
them and `mod_stop name=<name>` stops one until the next inject.

How to write a mod: the skill's
[tick mods](../.claude/skills/reagentlive/references/tick-mods.md).
