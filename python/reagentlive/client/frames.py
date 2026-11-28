"""Frames of the v2 wire and the MessagePack rules on the Python side.

A frame is a 16-byte little-endian header `{u32 length, u16 type, u16 flags,
u32 request_id, u32 seq}` and `length` bytes of body, at most `FRAME_BODY`.
A value longer than one frame goes as `chunk` frames (seq 0, 1, ...) and then
its `run` or `result` frame with the last slice; the receiver joins the
bodies in order and decodes the whole.

Encoding (the agent's rules, mirrored): Python `str` goes as MessagePack str
and `bytes` as bin (`use_bin_type`); in the agent both arrive as Lua strings.
Decoding takes str as `str` and bin as `bytes`; map keys may be integers,
floats or booleans (`strict_map_key=False`). An int past int64 sent as an
argument arrives in Lua as the same 64 bits (an address).
"""
from __future__ import annotations

import struct

import msgpack

FRAME_HEADER = 16
FRAME_BODY = 1 << 20
RUN, CANCEL, RESULT, CHUNK = 1, 2, 3, 4
_HEAD = struct.Struct('<IHHII')


class FrameError(ValueError):
    """A frame that breaks the wire's rules: the connection cannot go on."""


def encode(value) -> bytes:
    return msgpack.packb(value, use_bin_type=True)


def decode(data: bytes):
    """Defensive: a str that is not UTF-8 (the agent never sends one) decodes with U+FFFD."""
    return msgpack.unpackb(data, raw=False, strict_map_key=False, unicode_errors='replace')


def frames(frame_type: int, request_id: int, body: bytes) -> bytes:
    """`body` as frames: chunk frames for all but the last slice."""
    out = []
    seq = 0
    view = memoryview(body)
    while len(view) > FRAME_BODY:
        out.append(_HEAD.pack(FRAME_BODY, CHUNK, 0, request_id, seq))
        out.append(bytes(view[:FRAME_BODY]))
        view = view[FRAME_BODY:]
        seq += 1
    out.append(_HEAD.pack(len(view), frame_type, 0, request_id, seq))
    out.append(bytes(view))
    return b''.join(out)


def run_body(*, chunk: str | None = None, files: list[tuple[str, str]] | None = None, args: list | None = None,
             session: str | None = None, close: bool = False, mutating: bool = False, keep_last: bool = False,
             deadline_us: int = 0,
             max_bytes: int = 0, max_rows: int = 0) -> dict:
    """The run request as a map: only the keys that say something."""
    if chunk is None and not files:
        raise ValueError('a run needs a chunk or files')
    body: dict = {}
    if chunk is not None:
        body['chunk'] = chunk
    if files:
        body['files'] = [{'name': name, 'text': text} for name, text in files]
    if args:
        body['args'] = list(args)
    if session:
        body['session'] = session
    if close:
        body['close'] = True
    if mutating:
        body['mutating'] = True
    if keep_last:
        body['keep_last'] = True
    if deadline_us:
        body['deadline'] = deadline_us
    if max_bytes:
        body['max_bytes'] = max_bytes
    if max_rows:
        body['max_rows'] = max_rows
    return body


def encode_run(request_id: int, **fields) -> bytes:
    """A run request's frames; `fields` are `run_body`'s."""
    return frames(RUN, request_id, encode(run_body(**fields)))


def encode_cancel(request_id: int) -> bytes:
    return _HEAD.pack(0, CANCEL, 0, request_id, 0)


class FrameReader:
    """Joins the agent's frames into whole result envelopes, by request id.

    `max_value` bounds what one request's frames may join to (past it the stream
    is broken: `FrameError`), so a runaway stream never grows without end."""

    def __init__(self, decode=decode, max_value: int = 24 << 20):
        self._decode = decode
        self._max_value = max_value
        self._buffer = bytearray()
        self._parts: dict[int, list[bytes]] = {}
        self._sizes: dict[int, int] = {}
        self.frames = 0
        self.max_frame = 0

    def feed(self, data: bytes):
        """Yields `(request_id, envelope)` for each result completed by `data`."""
        for request_id, envelope, _ in self.feed_sized(data):
            yield request_id, envelope

    def feed_sized(self, data: bytes):
        """Yields `(request_id, envelope, body_bytes)` for each result completed by `data`."""
        self._buffer += data
        while len(self._buffer) >= FRAME_HEADER:
            length, frame_type, flags, request_id, seq = _HEAD.unpack_from(self._buffer)
            if flags or length > FRAME_BODY or frame_type not in (RESULT, CHUNK):
                raise FrameError(f'bad frame: type {frame_type}, flags {flags}, length {length}')
            if len(self._buffer) < FRAME_HEADER + length:
                break
            body = bytes(self._buffer[FRAME_HEADER:FRAME_HEADER + length])
            del self._buffer[:FRAME_HEADER + length]
            self.frames += 1
            self.max_frame = max(self.max_frame, length)
            parts = self._parts.setdefault(request_id, [])
            if seq != len(parts):
                raise FrameError(f'request {request_id}: frame {seq} out of sequence (expected {len(parts)})')
            size = self._sizes.get(request_id, 0) + length
            if size > self._max_value:
                raise FrameError(f'request {request_id}: its frames pass {self._max_value} bytes')
            self._sizes[request_id] = size
            parts.append(body)
            if frame_type == RESULT:
                del self._parts[request_id]
                del self._sizes[request_id]
                yield request_id, self._decode(b''.join(parts)), size
