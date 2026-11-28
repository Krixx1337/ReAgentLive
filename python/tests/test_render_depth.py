"""Rendering stays well under Python's recursion limit at the agent's nesting cap (encode.cpp's MaxDepth, 64), both
whole and as a digest."""
import sys

from reagentlive.budget import render

AGENT_MAX_DEPTH = 64


def nested(depth: int):
    value = {'leaf': 1, 'addr': 0x7ff6a1b2c3d0}
    for level in range(depth):
        value = {'level': level, 'rows': [value, {'n': level}]}
    return value


def test_the_nesting_cap_renders_whole_and_digested_with_room_to_spare():
    limit = sys.getrecursionlimit()
    try:
        sys.setrecursionlimit(AGENT_MAX_DEPTH * 6)  # well under the default 1000: rendering needs at most a few frames a level
        envelope = {'ok': True, 'value': nested(AGENT_MAX_DEPTH // 2 - 1)}  # each level is a map and a list: 64 deep
        whole = render(envelope, max_chars=0)
        assert whole.ok and '"leaf"' in whole.text
        digest = render(envelope, max_chars=400)
        assert digest.ok and len(digest.text) < 4000
    finally:
        sys.setrecursionlimit(limit)
