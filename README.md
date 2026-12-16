# ReAgentLive

**Ask your AI how any game works. Then tell it what to change.**

ReAgentLive plugs your AI assistant straight into a running game or app. It
doesn't guess from wikis or old forum posts: it looks inside the program
while it runs and comes back with the real answer, in minutes.

[![Watch the ReAgentLive showcase on YouTube](https://img.youtube.com/vi/4Ae5JMR1ScA/maxresdefault.jpg)](https://youtu.be/4Ae5JMR1ScA)

## What it looks like

**Explore**

> **You:** How does damage actually work in this game?
>
> **AI:** Each hit is the weapon's base damage, plus 2% per strength
> point, minus half the target's armor. Headshots multiply it by 1.5.
> Here are the values for every weapon you own, read live from the game.

**Change**

> **You:** This level is too hard for me. Make it easier.
>
> **AI:** Enemies on this level have 50% more health and hit 40% harder.
> I've set both back to normal. Want them weaker still?

**Mod**

> **You:** Make a mod that doubles the money from every pickup.
>
> **AI:** Done. It runs every frame and doubles each pickup as you grab
> it. Say the word and I'll switch it off.

Behind each answer, your AI searched the running game, read the real
values, followed the code that uses them and checked its own work. No
dumps, no rebuilds, no reverse engineering skills. (The numbers are made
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
- *"Make reloads twice as fast."* *"Give me more stamina."* *"Let me jump
  higher."*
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
- **Mods you can read and share.** Every mod your AI builds is a small Lua
  script: open it, tweak it, pass it to a friend.
- **Pro tools when you want them.** IDA integration for the deep dives.

## Get started

Paste this into your AI assistant:

```text
Read https://raw.githubusercontent.com/Krixx1337/ReAgentLive/main/docs/agents/setup.md and follow it.
```

It installs everything and checks that it works. You load ReAgentLive into
the game with any DLL loader; the setup can offer one. Then just ask your
question.

## More

| For | Guide |
|---|---|
| Install and connect | [Setup](docs/agents/setup.md) |
| Update | [Update](docs/agents/update.md) |
| Mods that start on their own | [Mods](docs/mods.md) |
| Your own scripts and commands | [Extensions](docs/extensions.md) |
| Display names, native members, labels | [Host names](docs/host-names.md) |
| IDA integration | [IDA loader](docs/ida-loader.md) |
| Write your own client | [Protocol](docs/protocol.md) |
| What changed per release | [Changelog](CHANGELOG.md) |

Contributing: [AGENTS.md](AGENTS.md). The code helper's libraries and
their licenses are in `bin/rizin-licenses/`.
