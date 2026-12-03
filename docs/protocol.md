# Client protocol

For writing your own client. The Python client is the executable
reference: `python/reagentlive/client/status.py`, `frames.py` and
`connection.py`.

## Discovery

The agent publishes a read-only status section named
`Local\\<prefix>-<pid>`. The prebuilt core agent uses prefix `reagentlive`;
the Unreal agent uses `reagentlive-ue`. The status header exposes the protocol
major (2), process, generation, registry hash, build, when the generation went
live and named-pipe endpoint. Tick fields show whether the host is running
engine or other ticks.

To find every agent, list the session's named sections, keep the
`<prefix>-<pid>` names (split at the last dash: prefixes may hold dashes) and
map each to check its magic, since other apps' sections can match the name.

The client checks magic, size and protocol major before connecting.
Generation changes invalidate the previous connection. See the status
reader for field offsets and header consistency checks.

## The board

Beside its status section the agent publishes a second section,
`Local\\<prefix>-<pid>-board4` (the layout's number last): every named session and a ring of recent
events, for any observer (a console, a GUI, a monitor). Map it with
`FILE_MAP_READ` only. Reading it needs no pipe, takes no connection slot,
runs no call and costs the target nothing. Only the live agent writes it.
The Python reader is `python/reagentlive/board.py`.

Everything is little-endian and naturally aligned. Text fields are UTF-8,
NUL-ended, already cut to their room; they are target-chosen text, so
escape or strip control characters before showing them. The section is
70,880 bytes: the header, 16 rows, then 256 events.

**Header** (offset 0, 96 bytes):

| Offset | Type | Field |
|---|---|---|
| 0 | u32 | magic `0x64624C52` ("RLbd"); 0 while a new generation rewrites the header |
| 4 | u32 | layout: 4 |
| 8 | u32 | size of the whole section in bytes |
| 12 | u32 | pid |
| 16 | u32 | generation (the status section's, of the agent writing the rows) |
| 20 | u32 | agent id |
| 24 | u32 | open connections |
| 28 | u32 | named sessions, shown in rows or not |
| 32 | u32 | rows: 16 |
| 36 | u32 | events: 256 |
| 40 | u64 | `next`: the seq the next event gets (the first event's seq is 1) |
| 48 | u64 | when this generation went live, as `GetTickCount64` |
| 56 | u64 | Lua memory used, every session's together, bytes |
| 64 | u64 | the cap on that memory, bytes |
| 72 | u32 | the tick's budget for calls, microseconds |
| 76 | u32 | tick mods listed, in any state |
| 80 | u32 | the tick mods' average per-tick costs, summed, microseconds |
| 84 | 12 bytes | reserved |

**Row** `i` (offset 96 + 328 i, 328 bytes), one named session. A tick
mod's session is named `mod:<name>`, owned by connection 0 (the agent),
and shows its mod's state:

| Offset | Type | Field |
|---|---|---|
| 0 | u32 | lock (the row's seqlock word) |
| 4 | u32 | state: 0 free, 1 queued, 2 running, 3 idle, 4 closing; a tick mod: 5 starting, 6 running, 7 waiting (a restart too), 8 paused (no game tick, a starting mod too), 9 stopping, 10 off |
| 8 | u64 | owner: the owning connection's id |
| 16 | u64 | calls started in the session |
| 24 | u64 | ticks a call of it ran on (a tick mod: ticks `on_tick` ran) |
| 32 | u64 | the agent tick it last ran on |
| 40 | u32 | cost of its last tick, microseconds (a tick mod: its `on_tick` slices only, never `on_start`) |
| 44 | u32 | average cost per tick over its last 2 to 4 seconds of running |
| 48 | u32 | the most one tick cost over the same time |
| 52 | u16 | a tick mod's strikes (3 turn it off) |
| 54 | u16 | a tick mod's restarts |
| 56 | 64 bytes | session name |
| 120 | 96 bytes | note (what the session last set with `rl.note`) |
| 216 | u32 | a tick mod's overruns: `on_tick` slices that ran past its Lua budget (soft: no strike) |
| 220 | u32 | a tick mod's `on_start` time, microseconds (not in the costs) |
| 224 | u64 | a tick mod's start, as `GetTickCount64`; 0 for other sessions |
| 232 | 96 bytes | a tick mod's reason: why it waits or pauses, or its last error when off |

**Event** at seq `s` (offset 5,344 + 256 (s mod 256), 256 bytes):

| Offset | Type | Field |
|---|---|---|
| 0 | u32 | lock (the event's seqlock word) |
| 4 | u32 | kind: 1 agent (an event, a failed check, or a host line such as `autoload: ...`), 2 call failed, 3 session open, 4 session close, 5 note, 6 tick mod (started, running, waiting, ready, slow (its first overrun), paused, resumed, restart, off, stopping, stopped) |
| 8 | u64 | seq: which event the slot holds |
| 16 | u64 | the agent tick it happened on |
| 24 | u64 | when, as `GetTickCount64` |
| 32 | 64 bytes | session name, or empty |
| 96 | 160 bytes | text |

**Reading a header:** read magic and generation; not the magic: no agent
yet, retry later. Copy the fields, read magic and generation again: both
unchanged, the copy is whole, else retry. A layout other than 4 or a size
below 70,880: refuse to read it.

**Reading a row or an event (seqlock):** read its lock word; odd means a
write is under way. Copy the whole entry, then read the lock again. Equal
and even: the copy is whole. A row: else retry; still odd after a few
dozen tries, it is busy, not free: read it on the next poll. A row with
state 0 is free.

**Following events:** keep the next seq you want, `n`. Read the header's
`next`. If `next - n` is above 256, the ring lapped you: count
`next - 256 - n` events lost and set `n = next - 256`. Then for each
`n < next`: read slot `n mod 256` under its seqlock. Its seq equal to `n`:
the event, go on. Its seq above `n`: overwritten, count it lost, go on.
Its seq below `n`, or the lock odd: not written yet; stop and try again on
the next poll, but after one second count it lost and go on (a writer
lapped mid-write leaves it so). Show lost counts; never drop them silently.
To see only new events, start with `n` = the header's `next`; never start
below 1 (an unwritten slot reads as seq 0).

**Lifetime:** the board lives as long as the agent or any reader holds it.
A takeover in the same process by an agent of the same layout keeps the
board and its ring (the seq goes on), clears the rows and writes the new
generation; follow it by watching the generation. An agent asked to stop
sets its header's magic to 0 first, so the board reads as no agent until
the newer one writes it; when that one writes another layout, its board
has another name. A process that exits leaves the board readable only while
you hold it: check the process (a `SYNCHRONIZE` handle), not the board.
To find every board, list the session's named objects for sections whose
names end in `-board` and a number, the layout: `<prefix>-<pid>-board4`.

**Versioning:** the layout number changes with any change to this layout,
and is in the section's name, so builds of two layouts in one process each
have their own section (a section keeps the size it was made with). Every
layout keeps the header's first five words (magic, layout, size, pid,
generation): a reader that finds no board of its layout lists the other
`-board<N>` sections of the process and names the layout whose generation
is the status section's, saying which side to update.
The board is independent of the status section's protocol major: a client
that ignores the board is unaffected by it.

## Frames

Requests and results travel over the discovered local named pipe.
A frame has a little-endian header:

| Field | Type |
|---|---|
| Body length | uint32 |
| Type | uint16 |
| Flags | uint16; zero |
| Request ID | uint32 |
| Sequence | uint32 |

Types are Run, Cancel, Result and Chunk. A long body is split across
ordered Chunk frames followed by a Run or Result frame containing its last
slice. Limits and exact constants live in `client/frames.py`.

Run and Result bodies use MessagePack. Cancel has no body and names the
request to cancel. Requests are correlated by ID; completed calls can
arrive out of order. Malformed frames close the connection.

## Calls and results

A Run contains Lua text and/or named text files, optional arguments and
session, the mutating flag and resource limits. The public
`run_body` implementation owns the exact keys. Read calls cannot use
mutating operations; write calls remain subject to runtime validation and
the workspace's agent instructions.

Named sessions retain Lua state between calls. Unnamed calls do not.
The result is a structured envelope with success/value or an error and
execution metadata. Use the public client to decode and render it.

## Compatibility

Use the wheel, DLL and helper from one matched release. `release.json`
records its artifact hashes, source revisions and protocol majors.

The helper is a separate local child process. Its transport is a
little-endian uint32 body length followed by MessagePack. The client checks
its `hello` response before sending analysis requests. It does not share
the agent frame protocol.

## Lifecycle

Cancelling a request, closing a session and stopping a client are distinct
operations. A disconnected or timed-out call does not authorize assuming
a target-side write was rolled back. Use the operation's documented
semantics and inspect the target before retrying a mutating call.

Installing a new release does not replace a loaded agent. Restart the
target before loading a replacement DLL.
