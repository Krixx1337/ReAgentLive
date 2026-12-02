# Client protocol

For writing your own client. The Python client is the executable
reference: `python/reagentlive/client/status.py`, `frames.py` and
`connection.py`.

## Discovery

The agent publishes a read-only status section named
`Local\\<prefix>-<pid>`. The prebuilt core agent uses prefix `reagentlive`;
the Unreal agent uses `reagentlive-ue`. The status header exposes the protocol
major, process, generation, registry hash, build and named-pipe endpoint. Tick
fields show whether the host is running engine or other ticks.

The client checks magic, size and protocol major before connecting.
Generation changes invalidate the previous connection. See the status
reader for field offsets and header consistency checks.

## The board

Beside its status section the agent publishes a second section,
`Local\\<prefix>-<pid>-board`: every named session and a ring of recent
events, for any observer (a console, a GUI, a monitor). Map it with
`FILE_MAP_READ` only. Reading it needs no pipe, takes no connection slot,
runs no call and costs the target nothing. Only the live agent writes it.
The Python reader is `python/reagentlive/board.py`.

Everything is little-endian and naturally aligned. Text fields are UTF-8,
NUL-ended, already cut to their room; they are target-chosen text, so
escape or strip control characters before showing them. The section is
69,056 bytes: the header, 16 rows, then 256 events.

**Header** (offset 0, 64 bytes):

| Offset | Type | Field |
|---|---|---|
| 0 | u32 | magic `0x64624C52` ("RLbd"); 0 while a new generation rewrites the header |
| 4 | u32 | layout: 1 |
| 8 | u32 | size of the whole section in bytes |
| 12 | u32 | pid |
| 16 | u32 | generation (the status section's, of the agent writing the rows) |
| 20 | u32 | agent id |
| 24 | u32 | open connections |
| 28 | u32 | named sessions, shown in rows or not |
| 32 | u32 | rows: 16 |
| 36 | u32 | events: 256 |
| 40 | u64 | `next`: the seq the next event gets |
| 48 | 16 bytes | reserved |

**Row** `i` (offset 64 + 216 i, 216 bytes), one named session:

| Offset | Type | Field |
|---|---|---|
| 0 | u32 | lock (the row's seqlock word) |
| 4 | u32 | state: 0 free, 1 queued, 2 running, 3 idle, 4 closing |
| 8 | u64 | owner: the owning connection's id |
| 16 | u64 | calls started in the session |
| 24 | u64 | ticks a call of it ran on |
| 32 | u64 | the agent tick it last ran on |
| 40 | u32 | cost of its last tick, microseconds |
| 44 | u32 | average cost per tick over its last 2 to 4 seconds of running |
| 48 | u32 | the most one tick cost over the same time |
| 52 | u32 | reserved |
| 56 | 64 bytes | session name |
| 120 | 96 bytes | note (what the session last set with `rl.note`) |

**Event** at seq `s` (offset 3,520 + 256 (s mod 256), 256 bytes):

| Offset | Type | Field |
|---|---|---|
| 0 | u32 | lock (the event's seqlock word) |
| 4 | u32 | kind: 1 agent, 2 call failed, 3 session open, 4 session close, 5 note |
| 8 | u64 | seq: which event the slot holds |
| 16 | u64 | the agent tick it happened on |
| 24 | u64 | when, as `GetTickCount64` |
| 32 | 64 bytes | session name, or empty |
| 96 | 160 bytes | text |

**Reading a header:** read magic and generation; not the magic: no agent
yet, retry later. Copy the fields, read magic and generation again: both
unchanged, the copy is whole, else retry. A layout other than 1 or a size
below 69,056: refuse to read it.

**Reading a row or an event (seqlock):** read its lock word; odd means a
write is under way. Copy the whole entry, then read the lock again. Equal
and even: the copy is whole. A row: else retry. A row with state 0 is free.

**Following events:** keep the next seq you want, `n`. Read the header's
`next`. If `next - n` is above 256, the ring lapped you: count
`next - 256 - n` events lost and set `n = next - 256`. Then for each
`n < next`: read slot `n mod 256` under its seqlock. Its seq equal to `n`:
the event, go on. Its seq above `n`: overwritten, count it lost, go on.
Its seq below `n`, or the lock odd: not written yet; stop and try again on
the next poll, but after one second count it lost and go on (a writer
lapped mid-write leaves it so). Show lost counts; never drop them silently.
To see only new events, start with `n` = the header's `next`.

**Lifetime:** the board lives as long as the agent or any reader holds it.
A takeover in the same process keeps the board and its ring (the seq goes
on), clears the rows and writes the new generation; follow it by watching
the generation. A process that exits leaves the board readable only while
you hold it: check the process (a `SYNCHRONIZE` handle), not the board.
To find every board, list the session's named objects for sections whose
names end in `-board`; the name is `<prefix>-<pid>-board`.

**Versioning:** the layout number changes with any change to this layout.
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
