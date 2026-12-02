# ReAgentLive

**Ask your AI how any game works. Then tell it what to change.**

ReAgentLive plugs your AI assistant straight into a running game or app. It
doesn't guess from wikis or old forum posts: it looks inside the program
while it runs and comes back with the real answer, in minutes.

## What it looks like

You're stuck on a level. You ask:

> **You:** This level is too hard for me. Make it easier.

Your AI goes to work inside the game:

1. Finds the enemies around you and reads their live stats.
2. Finds what makes this level harder than the last one: enemies here have
   **50%** more health and hit **40%** harder.
3. Brings both back down and checks the change took.
4. Turns that into a mod, so every enemy that spawns later gets it too.

> **AI:** This level gives enemies 50% more health and 40% more damage.
> I've set both back to normal. Enemies that spawn from now on get the
> same treatment. Want them weaker still?

No dumps, no rebuilds, no reverse engineering skills. (The numbers are made
up; the steps are real.)

## What you can do

**Ask how anything works**
- *"How does the damage formula work?"* The real formula, with the exact
  numbers the game uses.
- *"What are the real drop chances?"* The actual loot tables and odds,
  not the community's best guess.
- *"What does this upgrade actually do?"* The real stats, not the
  tooltip.

**Mod it by describing it**
- *"Make reloads twice as fast."* *"Give me more stamina."* *"Double my
  money."*
- Your AI finds the right values, tries the change live, and turns it into
  a mod that keeps running.
- No coding, no tools to learn. You describe it, your AI builds it.

**See what's hidden**
- Settings the game never shows you, values the server changes at run
  time, the real stats behind every item.
- It catches the traps too: when the number in the game files isn't the
  one the game actually uses, it finds the real one.

## Works with

| Target | What your AI gets |
|---|---|
| **Unreal Engine 4 and 5 games** | Everything: every class and value by name, Blueprint logic decoded, the game's own functions callable, full SDK dumps in seconds |
| **Any other Windows game or app** | Memory, code and live values: find anything, read it, change it, follow the code that uses it |

Packed and protected programs included. Runs on 64-bit Windows.

## Why it's cool

- **Live, not guesswork.** Your AI reads the program while it runs, so it
  sees what's really happening right now.
- **Minutes, not weeks.** Questions that take reverse engineers days come
  back in a few minutes of your AI working on its own.
- **Made for AI.** Every tool is built for an AI assistant to drive: Claude
  Code, Codex, Cursor or any assistant with MCP. You just talk to it.
- **Pro tools when you want them.** IDA integration for the deep dives.

## Get started

Paste this into your AI assistant:

```text
Read https://raw.githubusercontent.com/Krixx1337/ReAgentLive/v2-preview/docs/agents/setup.md and follow it.
```

It installs everything and checks that it works. You load ReAgentLive into
the game with any DLL loader; the setup can offer one. Then just ask your
question.

## More

| For | Guide |
|---|---|
| Install and connect | [Setup](docs/agents/setup.md) |
| Update | [Update](docs/agents/update.md) |
| Your own scripts and commands | [Extensions](docs/extensions.md) |
| Display names, native members, labels | [Host names](docs/host-names.md) |
| IDA integration | [IDA loader](docs/ida-loader.md) |
| Write your own client | [Protocol](docs/protocol.md) |

Contributing: [AGENTS.md](AGENTS.md). The code helper's libraries and
their licenses are in `bin/rizin-licenses/`.
