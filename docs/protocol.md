# Client protocol

For writing your own client. The Python client is the executable
reference: `python/reagentlive/client/status.py`, `frames.py` and
`connection.py`.

## Discovery

The agent publishes a read-only status section named
`Local\\<prefix>-<pid>`. The prebuilt core agent uses prefix `reagentlive`;
the Unreal agent uses `reagentlive-ue`. The status header exposes the protocol
major (3), process, generation, registry hash, build, when the generation went
live and named-pipe endpoint. Tick fields show whether the host is running
engine or other ticks.

To find every agent, list the session's named sections, keep the
`<prefix>-<pid>` names (split at the last dash: prefixes may hold dashes) and
map each to check its magic, since other apps' sections can match the name.

The client checks magic, size and protocol major before connecting.
Generation changes invalidate the previous connection. See the status
reader for field offsets and header consistency checks.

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
