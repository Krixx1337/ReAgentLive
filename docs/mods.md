# Mods that start on their own

Drop a mod's `.lua` file into the game's mods folder and it starts every
time you load ReAgentLive into that game: no AI and no terminal needed.

- **The folder:** `%USERPROFILE%\.reagentlive\mods\<game exe name>\`,
  without `.exe` (with `REAGENTLIVE_HOME` set: `<that>\mods\<game exe
  name>\`). Loading ReAgentLive into the game creates it, and
  `python -m reagentlive console` shows its path.
- **The files:** every `.lua` file directly in the folder is one mod,
  named after the file, started in alphabetical order. To turn one off,
  rename it (`fly.lua.off`) or move it into a subfolder.
- **Starting:** the Unreal DLL arms its game tick for the mods (the same
  checked arm the AI uses; putting a file in the folder is your OK) and
  they run once the game ticks. An empty folder changes nothing. The core
  DLL has no game tick: its mods stay paused.
- **Watching and stopping:** they are ordinary mods: the console and
  `mod list` show them, `mod stop <name>` stops one until the next load.
  At most 4 run at once.
- **When something is wrong:** a file that cannot be read (save it as
  UTF-8) or has an error shows `off` with the reason; the other mods still
  run.
- **Crash guard:** if the game crashed while the mods started, the next
  load skips them once and the console says so. Fix the mod or rename it
  to `.off`, then load again.

## The status window

Loading the Unreal DLL opens a console window (`reagentlive console`) that
shows the game, your mods and their errors live. It closes on its own a
few seconds after the game exits. If the game crashed, a mod went `off`
or an error just happened, it stays open with the reason until you press
Enter. Loading again into the same game reuses the open window.

- **Turn it off or on:** set `"console"` to `false` or `true` in
  `%USERPROFILE%\.reagentlive\console.json` (`<REAGENTLIVE_HOME>\console.json`
  when that is set). Setup writes this file; `"command"` is the Python
  that runs the window, starting with its full path (an update rewrites
  it).
- **No window?** The console's event list (`python -m reagentlive
  console`, started by hand) says why: no `console.json` (run setup), an
  invalid file, a command without a full path or that failed to start,
  or a game whose launcher
  does not let child windows outlive it.

How to write a mod: the skill's
[tick mods](../.claude/skills/reagentlive/references/tick-mods.md).
