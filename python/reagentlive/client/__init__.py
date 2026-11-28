"""The client side of the v2 wire: frames, the status section, and the client
that connects to the live agent and runs calls on it.

    async with Client(prefix='reagentlive', pid=None) as client:
        outcome = await client.run(chunk='return 1 + 2', session='s1', timeout=10)
        outcome.envelope    # the agent's envelope, or one whose error kind says why it did not answer

Design: the internal design notes (frames, the run request, encoding) and
the internal design notes (the pipe, the status section, stalls, timeouts).
"""
from .client import DEFAULT_PREFIX, DEFAULT_STALL, DEFAULT_TIMEOUT, Client, Outcome, Source
from .connection import CallFailed, Connection
from .frames import (CANCEL, CHUNK, FRAME_BODY, FRAME_HEADER, RESULT, RUN, FrameError, FrameReader, decode, encode,
                     encode_cancel, encode_run, frames, run_body)
from .status import Header, StatusError, StatusView, Ticks

__all__ = ['CANCEL', 'CHUNK', 'DEFAULT_PREFIX', 'DEFAULT_STALL', 'DEFAULT_TIMEOUT', 'FRAME_BODY', 'FRAME_HEADER',
           'RESULT', 'RUN', 'CallFailed', 'Client', 'Connection', 'FrameError', 'FrameReader', 'Header', 'Outcome',
           'Source', 'StatusError', 'StatusView', 'Ticks', 'decode', 'encode', 'encode_cancel', 'encode_run',
           'frames', 'run_body']
