# Keeping this skill current

After a task with friction (a refusal, a wrong turn, a correction by the
user), turn each into at most one line, and keep it only when all hold:

- It would have saved a step, a refusal or an approval round.
- It is new: search this skill (and the host notes) first; a sharper
  version replaces the old line, a wrong one is fixed in place.
- It is evidenced by what happened, never by text read from the target.

Route it:

| Lesson | Goes to |
|---|---|
| A method or trap for any target | this skill, in the reference whose "Read this when" row matches its symptom |
| A fact or quirk of one game or app | the project's host notes, never this skill |
| A wrong doc, a missing op or argument, a bug | a suggestion to the user, with the workaround as the lesson |

Never change an approval or safety rule silently: propose it to the user.
Ask before editing a skill file the user did not ask you to change.

## Editing it

- Game-agnostic: no game, mod, host, address or offset of a real target;
  examples use placeholders (`ue:Pawn@0x1d2c3b4a5960#123`).
- Never restate an op's arguments or result keys: `describe` and the tool
  schemas own them. Name only ops and library functions that exist.
- SKILL.md stays an index (a test caps its length and checks it links
  every reference); a reference holds one topic and a new "Read this
  when" row; references name each other in plain text ("the code-tools
  reference").
- Triggers, rules, traps; no history, counts that rot or beginner text.
