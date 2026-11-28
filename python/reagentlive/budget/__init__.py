"""The result budget: a decoded result envelope as the LLM reads it.

    from reagentlive.budget import render, Options
    out = render(envelope, max_chars=25000, session='s1', options=Options(tick_budget_us=4000))
    out.text    # the value, or a structural digest past max_chars, behind one status line when it matters
    out.log     # ids, ticks and the budget's numbers for the Python log

`render_value` renders a bare value uncut; `digest` builds the digest alone.
Design: the internal design notes
"""
from .digest import Digest, Profile, digest
from .render import (ADDRESS_KEYS, ADDRESS_SUFFIXES, DEFAULT_BIN_CAP, DEFAULT_OPTIONS, DEFAULT_TICK_BUDGET_US,
                     Options, display, hex_address, render_value)
from .result import DEFAULT_MAX_CHARS, Rendered, render

__all__ = ['ADDRESS_KEYS', 'ADDRESS_SUFFIXES', 'DEFAULT_BIN_CAP', 'DEFAULT_MAX_CHARS', 'DEFAULT_OPTIONS',
           'DEFAULT_TICK_BUDGET_US', 'Digest', 'Options', 'Profile', 'Rendered', 'digest', 'display',
           'hex_address', 'render', 'render_value']
