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
   name>\`). The log in it, `log.txt`, shows the exact path.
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
16:01:09.120  reagentlive-unreal 0.9.0 in process 4242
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

### When something goes wrong

| The log says | What to do |
|---|---|
| `mod x: off: x.lua:3: ...` | That line of the file has an error: fix it, then re-inject. |
| `mod x: error: ...; restarting (strike 1 of 3)` | Nothing yet: the mod restarts on its own; after 3 errors it goes `off`. |
| `... is UTF-16 ...: save it as UTF-8` | Re-save the file as UTF-8, then re-inject. |
| `... past the 1024 KiB cap` | A mod file can be at most 1024 KB. |
| `... at most 4 mods run at once` | Remove a mod from the folder, then re-inject. |
| `... its mod name x is y.lua's too` | Two files give the same mod name: rename one. |
| `mods skipped once because the last start crashed` | Fix or remove the mod that crashed, then re-inject. |
| `game tick: not armed: ...` | The mods can't run in this game yet: ask your AI. |
| `mod x: paused: ...` or `mod x: waiting: ...` | Nothing: the mod goes on when the game runs again. |
| `mod x: slow: ...` | The mod does a lot in one frame. It keeps running; ask your AI to spread its work over frames. |
| anything else | Ask your AI to look at it. |

### For developers

Mods from the folder are ordinary tick mods: `mod_list` shows them (state,
strikes, restarts, per-tick cost) and `mod_stop name=<name>` stops one
until the next inject. Watch the log live with `Get-Content -Wait`.

How to write a mod: the skill's
[tick mods](../.claude/skills/reagentlive/references/tick-mods.md).
