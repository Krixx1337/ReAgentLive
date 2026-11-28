"""The Python frames on their own: split, join, sequence and header checks."""
import struct

import pytest

from reagentlive.client import (CHUNK, FRAME_BODY, RESULT, RUN, FrameError, FrameReader, decode, encode, encode_cancel,
                                encode_run, frames, run_body)

HEAD = struct.Struct('<IHHII')


def heads(data):
    out, at = [], 0
    while at < len(data):
        length, kind, flags, request, seq = HEAD.unpack_from(data, at)
        out.append((length, kind, flags, request, seq))
        at += 16 + length
    assert at == len(data)
    return out


def test_a_small_request_is_one_run_frame():
    data = encode_run(5, chunk='return 1', session='s')
    (length, kind, flags, request, seq), = heads(data)
    assert (kind, flags, request, seq) == (RUN, 0, 5, 0)
    assert decode(data[16:]) == {'chunk': 'return 1', 'session': 's'}


def test_a_long_request_splits_into_chunk_frames():
    data = encode_run(9, chunk='x' * (FRAME_BODY * 2 + 10))
    found = heads(data)
    assert [kind for _, kind, *_ in found] == [CHUNK, CHUNK, RUN]
    assert [seq for *_, seq in found] == [0, 1, 2]
    assert all(length <= FRAME_BODY for length, *_ in found)


def test_run_body_keeps_only_what_says_something():
    assert run_body(chunk='c') == {'chunk': 'c'}
    full = run_body(files=[('a.lua', 'x=1')], chunk='c', args=[1], session='s', close=True, mutating=True,
                    deadline_us=10, max_bytes=20, max_rows=30)
    assert full['files'] == [{'name': 'a.lua', 'text': 'x=1'}]
    assert full['deadline'] == 10 and full['max_rows'] == 30
    with pytest.raises(ValueError):
        run_body()


def test_the_reader_joins_split_results_in_any_feed_size():
    envelope = {'request_id': 3, 'ok': True, 'value': b'\0' * (FRAME_BODY + 100)}
    data = frames(RESULT, 3, encode(envelope))
    reader = FrameReader()
    got = []
    for at in range(0, len(data), 65536):
        got.extend(reader.feed(data[at:at + 65536]))
    assert got == [(3, envelope)]
    assert reader.frames == 2


def test_the_reader_refuses_broken_frames():
    with pytest.raises(FrameError):
        list(FrameReader().feed(HEAD.pack(0, RESULT, 1, 1, 0)))
    with pytest.raises(FrameError):
        list(FrameReader().feed(HEAD.pack(0, CHUNK, 0, 1, 1)))
    assert encode_cancel(4) == HEAD.pack(0, 2, 0, 4, 0)
