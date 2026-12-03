"""A result envelope as the LLM reads it: one JSON document, the value or a digest
past `max_chars`, with `status`, `notices` and `error` first when they matter, and
a record for the log.

The envelope is `{request_id, ok, value | error, first_tick, last_tick, held_us,
held_lua_us, thread, truncated}` (held_lua_us: the Lua part of the longest tick held); an error body is `{kind, message, traceback, chunk_line, op,
partial}`. A failed call whose rows were emitted before the error carries them
as `value` beside `error`.

The document: with nothing to say beside the value, the value as it is. Else a
map whose first keys are `target` (the agent that answered, on the MCP server), `status` (one line),
`notices` (a list), `names` (the host's readable names shown, readable to raw) and `error`,
then the value: a map's own keys, or `result` for anything else (a list, a
scalar, an empty map, a failed call's partial rows, a map with one of these keys itself), or
`digest` for a cut value. A map value holding one of the keys is always under
`result`, so a reader never mistakes its keys for these.
"""
from __future__ import annotations

from dataclasses import dataclass

from .digest import digest
from .render import DEFAULT_OPTIONS, Options, display, dumps

DEFAULT_MAX_CHARS = 25000
RESERVED = frozenset({'target', 'status', 'notices', 'names', 'error', 'result', 'digest'})


@dataclass(frozen=True)
class Rendered:
    text: str            # What the LLM sees: one JSON document.
    ok: bool
    cut: bool            # A digest stands for the value.
    truncated: bool      # Cut here, or by the agent (max_bytes, max_rows).
    total: int | None    # Entries in the digest's main list, when cut.
    shown: int | None    # Rows the digest shows, when cut.
    chars: int           # The whole value's rendering, in characters.
    log: dict            # The envelope's ids and ticks and the budget's numbers, for the Python log.


def status(envelope: dict, cut: str | None, session: str | None, options: Options) -> str | None:
    """The one status line, or None when nothing matters."""
    parts = []
    if cut:
        parts.append(cut)
    if envelope.get('truncated'):
        text = 'the agent cut the value at max_bytes or max_rows'
        if not cut:
            text += (f'; all of it is `last` in session {dumps(session)}' if session is not None
                     else '; rerun with a session name or a narrower chunk')
        parts.append(text)
    first, last = envelope.get('first_tick'), envelope.get('last_tick')
    if isinstance(first, int) and isinstance(last, int) and last > first:
        parts.append(f'spanned {last - first + 1} ticks')
    held = envelope.get('held_us')
    if isinstance(held, (int, float)) and held > options.tick_budget_us:
        lua = envelope.get('held_lua_us')
        engine = held - lua if isinstance(lua, (int, float)) else 0
        # Engine time is named only when it is a real share of the tick (a tenth or more), else it is noise.
        part = f' (Lua {lua} us, {engine} us in engine calls)' if engine * 10 >= held and engine > 0 else ''
        parts.append(f'held one tick {held} us{part}, over the {options.tick_budget_us} us tick budget '
                     '(soft: no error; rl.yield() between slow steps spreads it)')
    return '; '.join(parts) if parts else None


def error_body(error: dict) -> dict:
    """An error body as the document's `error`: kind and message first, absent keys left out."""
    out = {'kind': error.get('kind', 'agent'), 'message': error.get('message', '')}
    if error.get('chunk_line') is not None:
        out['chunk_line'] = error['chunk_line']
    if error.get('op'):
        out['op'] = error['op']
    if error.get('traceback'):
        out['traceback'] = str(error['traceback']).splitlines()
    if error.get('partial'):
        out['partial'] = 'rows were emitted before the error; result (or digest) holds them, incomplete'
    return out


def document(head: dict, data, has_value: bool, wrap: bool = False):
    """The one JSON document: the head's keys first, then the value (see the module's docstring)."""
    clash = isinstance(data, dict) and not RESERVED.isdisjoint(data)
    if not head:
        if not has_value:
            return None
        return {'result': data} if clash else data
    out = dict(head)
    if has_value:
        if isinstance(data, dict) and data and not clash and not wrap:
            out.update(data)
        else:
            out['result'] = data
    return out


def render(envelope: dict, *, max_chars: int = DEFAULT_MAX_CHARS, session: str | None = None,
           options: Options = DEFAULT_OPTIONS, notices=(), more: str | None = None,
           names: dict | None = None, target: str | None = None) -> Rendered:
    """What the LLM reads for one call. `max_chars` 0 means no budget. `session` is the
    session the call named, None for an ephemeral one (its value is not kept). `notices`:
    lines the frontend adds (a snapshot copied, a live read). `more`: for a tool that keeps
    no session, how its own arguments narrow the result (the digest's way on). `names`: the host's readable
    names the value shows outside a row's own `name`, readable to raw (names.py). `target`: the agent that
    answered, named first (verbs/targets.py)."""
    ok = bool(envelope.get('ok'))
    error = None if ok else (envelope.get('error') or {})
    head: dict = {}
    if notices:
        head['notices'] = list(notices)
    if names:
        head['names'] = dict(sorted(names.items()))
    if error is not None:
        head['error'] = error_body(error)
    has_value = 'value' in envelope and (ok or envelope.get('value') is not None)
    value = envelope.get('value')
    data = display(value, options) if has_value else None
    whole = dumps(data) if has_value else ''
    chars = len(whole)
    line = status(envelope, None, session, options)
    plain = {'status': line, **head} if line else head
    if target is not None:
        plain = {'target': target, **plain}
    doc = document(plain, data, has_value, wrap=error is not None)
    out = 'null' if doc is None else dumps(doc)
    cut_line = None
    total = shown = None
    if has_value and max_chars and len(out) > max_chars:
        cut_line = f'cut to a digest: the value is {chars} characters, past max_chars {max_chars}'
        line = status(envelope, cut_line, session, options)
        head = {'status': line, **head}
        if target is not None:
            head = {'target': target, **head}
        found = digest(value, chars, max(max_chars - len(dumps(head)) - 40, 0), session, options, more)
        total = found.total

        def put():
            body = {key: item for key, item in found.body.items() if key != 'chars'}
            return dumps({**head, 'digest': {'chars': chars, 'max_chars': max_chars, **body}})
        out = put()
        # The digest sized its parts by their text; JSON's escapes can still add a little: drop rows, then shape.
        while len(out) > max_chars and found.drop():
            out = put()
        shown = found.shown
    log = {key: envelope.get(key) for key in ('request_id', 'first_tick', 'last_tick', 'held_us', 'thread')
           if envelope.get(key) is not None}
    log.update(ok=ok, chars=chars, returned=len(out), digest=cut_line is not None,
               truncated=bool(envelope.get('truncated')) or cut_line is not None)
    if error is not None:
        log['error'] = error.get('kind', 'agent')
    if total is not None:
        log.update(total=total, shown=shown)
    return Rendered(out, ok, cut_line is not None, log['truncated'], total, shown, chars, log)


def refusal(kind: str, message: str) -> str:
    """A frontend's own refusal (a bad tool name, a missing argument) as the same document a failed call gives."""
    return dumps({'error': {'kind': kind, 'message': message}})
